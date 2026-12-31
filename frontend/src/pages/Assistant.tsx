import { lazy, Suspense, useRef } from "react";
import { Link } from "react-router-dom";
import { secondaryButtonClass } from "../components/ui";
import { MachineNotice, MachineTag } from "../features/machines/MachineParts";
import { useMachineView } from "../features/machines/machines";
import { SHELL_TOPBAR_CLASS, ShellMenuButton, useShell } from "../layouts/shell";

const AssistantChat = lazy(() => import("../features/workflows/AssistantChat"));
const loading = <div className="grid h-full place-items-center text-sm text-zinc-400">AIアシスタントを読み込み中...</div>;

/** 会話を置いた機械が使えないとき。 */
function AssistantAway() {
  const shell = useShell();
  return <section className="flex h-full min-h-0 flex-col bg-zinc-50 dark:bg-zinc-950">
    <div className={SHELL_TOPBAR_CLASS}>
      <div className="flex h-14 min-w-0 items-center gap-1 px-3 md:px-5">
        <ShellMenuButton className="-ml-1.5" />
        <h1 className="min-w-0 flex-1 truncate px-2 text-[15px] font-semibold tracking-tight">AI アシスタント</h1>
        <MachineTag />
        {shell?.extras}
      </div>
    </div>
    <div className="min-h-0 flex-1 overflow-y-auto p-4">
      <div className="mx-auto max-w-2xl space-y-4">
        <MachineNotice seen="chats" label="最後に見た会話" />
        <Link to="/assistant" className={secondaryButtonClass}>この機械の会話へ戻る</Link>
      </div>
    </div>
  </section>;
}

/** ワークフロー画面に従属しないAIアシスタントの第一級route。 */
export default function AssistantPage() {
  const { ready, checking } = useMachineView();
  // 1 度開いた会話は、相手の機械が途中で寝ても閉じない（書きかけの文と、読んでいる回答を残す）
  const opened = useRef(false);
  if (checking) return loading;
  opened.current ||= ready;
  return opened.current ? <Suspense fallback={loading}><AssistantChat /></Suspense> : <AssistantAway />;
}
