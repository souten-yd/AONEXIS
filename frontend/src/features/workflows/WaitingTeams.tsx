/** AI アシスタントの上の行の小さな印: 「どの会話のどのチームが、私の判断を待っているか」を全チーム横断で出す（2026-12-20）。
 *
 *  利用者「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で」。待ちが無ければ何も出さない。
 *  あれば Nexarch のアクセントの小さな札 1 つ。押すと一覧（チーム名・待っている種類）が開き、会話があればその会話へ、
 *  無ければ Nexarch のチームの画面へ行く。数は NavBadge と同じ軽い口（GET /commander/teams/attention）を読む。 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchTeamsAttention } from "../../api/commander";
import { IconCommander } from "../../navigation";

const KIND: Record<string, string> = {
  question: "質問", stopped: "リーダー停止", stuck: "仕事の停止", draft: "下書きの確認待ち", land: "取り込み待ち",
};

export function WaitingTeams({ currentConversation, busy, onOpen }: {
  currentConversation: string; busy: boolean; onOpen: (conversationId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const { data } = useQuery({
    queryKey: ["commander-teams", "attention"], queryFn: fetchTeamsAttention,
    refetchInterval: 30_000, refetchIntervalInBackground: false, staleTime: 10_000, retry: false,
  });
  const items = data?.items ?? [];
  if (!items.length) return null;
  return (
    <div className="relative shrink-0" data-waiting-teams>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="dialog"
        aria-label={`判断待ち ${items.length} チーム`} title="Nexarch のチームがあなたの判断を待っています"
        className="flex min-h-11 items-center gap-1 rounded-xl px-2 text-xs font-semibold text-amber-800 transition-colors hover:bg-amber-100/70 dark:text-amber-200 dark:hover:bg-amber-500/15">
        <span aria-hidden className="text-base"><IconCommander /></span>
        <span className="num rounded-full bg-amber-500 px-1.5 leading-5 text-white">{items.length}</span>
      </button>
      {open && (
        <div role="dialog" aria-label="判断待ちのチーム"
          className="absolute right-0 top-full z-30 mt-1 w-72 max-w-[calc(100vw-1.5rem)] rounded-2xl border border-zinc-200 bg-white p-1.5 text-sm shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
          <p className="px-2 py-1 text-xs font-semibold text-zinc-500">あなたの判断待ち</p>
          <ul>
            {items.map((item) => {
              const label = `${item.name}・${KIND[item.kind] ?? item.kind}${item.count > 1 ? ` ほか ${item.count - 1}` : ""}`;
              const here = item.conversation_id && item.conversation_id === currentConversation;
              const cls = "flex min-h-11 w-full items-center gap-2 rounded-xl px-2 py-1.5 text-left hover:bg-zinc-100 disabled:opacity-50 dark:hover:bg-zinc-800";
              return (
                <li key={item.team_id}>
                  {item.conversation_id ? (
                    <button type="button" className={cls} disabled={busy && !here} data-waiting-team={item.team_id}
                      onClick={() => { setOpen(false); if (!here) onOpen(item.conversation_id!); }}>
                      <span className="min-w-0 flex-1 truncate">{label}</span>
                      <span className="shrink-0 text-xs text-zinc-400">{here ? "この会話" : "会話へ"}</span>
                    </button>
                  ) : (
                    <Link className={cls} data-waiting-team={item.team_id} onClick={() => setOpen(false)}
                      to={`/commander?view=team&team=${encodeURIComponent(item.team_id)}`}>
                      <span className="min-w-0 flex-1 truncate">{label}</span>
                      <span className="shrink-0 text-xs text-zinc-400">Nexarch へ</span>
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
