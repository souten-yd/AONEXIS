import { lazy, Suspense, useState } from "react";
import { useMediaQuery } from "../hooks/useMediaQuery";
// PC（1360px〜）だけの脇の列と空の姿。最初に読む JS を増やさないよう、広い画面のときだけ後から読む
const TerminalSideLazy = lazy(() => import("../features/terminal/TerminalSide").then((m) => ({ default: m.TerminalSide })));
const TerminalEmptyLazy = lazy(() => import("../features/terminal/TerminalSide").then((m) => ({ default: m.TerminalEmpty })));
function TerminalSide(props: React.ComponentProps<typeof TerminalSideLazy>) { return useMediaQuery("(min-width: 1360px)") ? <Suspense fallback={null}><TerminalSideLazy {...props} /></Suspense> : null; }
function TerminalEmpty(props: React.ComponentProps<typeof TerminalEmptyLazy>) { return useMediaQuery("(min-width: 1360px)") ? <Suspense fallback={null}><TerminalEmptyLazy {...props} /></Suspense> : null; }
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMachine } from "../api/machine";
import { useToasts } from "../stores";
import { ConfirmDialog, EmptyState, IconButton, Skeleton, primaryButtonClass } from "../components/ui";
import { IconPlus, IconSettings } from "../components/icons";
import { PageHeader } from "../components/PageHeader";
import { useSessionOrder } from "../features/terminal/useSessionOrder";
import { useDragReorder } from "../features/terminal/useDragReorder";
import { MachineNotice, MachineSwitch } from "../features/machines/MachineParts";
import { useMachineView } from "../features/machines/machines";

const XtermView = lazy(() => import("../features/terminal/XtermView"));
const XtermViewV2 = lazy(() => import("../features/terminal/XtermViewV2"));
const TerminalAutomationPanel = lazy(() => import("../features/terminal/TerminalAutomationPanel"));

interface TerminalSession {
  id: string;
  name: string;
  created_at: number;
  attached: boolean;
  persistent: boolean;
  program: string;
  cwd: string;
  pid: number;
  activity_at: number;
  alive: boolean;
  workload: "idle" | "running";
  engine: "v1" | "v2-lab";
}

export default function TerminalPage() {
  const [searchParams] = useSearchParams();
  const { api, key, here } = useMachine();
  const { ready, view } = useMachineView();
  const terminalLabV2 = searchParams.get("terminalLab") === "v2";
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  // チャットの返事の「▶ 実行」から遷移してきたとき: ?session= で開くセッションと、流し込む本文の受け渡し
  // （sessionStorage。XtermView が接続した後で、既存の入力の道を通して端末にそのまま見える）
  const [autoRun, setAutoRun] = useState<{ text: string } | null>(() => {
    try {
      const stored = JSON.parse(sessionStorage.getItem("control-deck:terminal-autorun") || "null");
      if (stored && typeof stored.sessionId === "string" && typeof stored.text === "string"
        && stored.sessionId === searchParams.get("session")) {
        return { text: stored.text };
      }
    } catch { /* 壊れた記録は無視 */ }
    return null;
  });
  const clearAutoRun = () => {
    setAutoRun(null);
    try { sessionStorage.removeItem("control-deck:terminal-autorun"); } catch { /* 消せなくても再実行は鍵で防ぐ */ }
  };
  const [active, setActive] = useState<string | null>(searchParams.get("session"));
  const [killing, setKilling] = useState<string | null>(null);
  const [automationOpen, setAutomationOpen] = useState(false);
  const [automationSession, setAutomationSession] = useState<string | null>(null);
  const [v2LabSessions, setV2LabSessions] = useState<string[]>(() => {
    try {
      const stored = JSON.parse(sessionStorage.getItem(key("control-deck:terminal-v2-lab-sessions")) || "[]");
      return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : [];
    } catch {
      return [];
    }
  });

  const rememberV2Session = (id: string) => {
    setV2LabSessions((current) => {
      const next = current.includes(id) ? current : [...current, id];
      try { sessionStorage.setItem(key("control-deck:terminal-v2-lab-sessions"), JSON.stringify(next)); } catch { /* tab内stateを維持 */ }
      return next;
    });
  };
  const forgetV2Session = (id: string) => {
    setV2LabSessions((current) => {
      const next = current.filter((candidate) => candidate !== id);
      try { sessionStorage.setItem(key("control-deck:terminal-v2-lab-sessions"), JSON.stringify(next)); } catch { /* tab内stateを維持 */ }
      return next;
    });
  };

  const { data, isLoading } = useQuery({
    queryKey: ["terminals"],
    queryFn: () => api<{ tmux: boolean; tmux_install?: string; sessions: TerminalSession[] }>("/terminals"),
    enabled: ready,
    refetchInterval: active ? 3_000 : 10_000,
  });
  const visibleSessions = (data?.sessions ?? []).filter(
    (session) => session.engine !== "v2-lab" || v2LabSessions.includes(session.id),
  );
  const { ordered, move } = useSessionOrder(visibleSessions);
  const { dragging, over, handleProps, rowRef } = useDragReorder(ordered.map((s) => s.id), move);

  const create = async () => {
    try {
      const s = await api<{ id: string }>(terminalLabV2 ? "/terminals?engine=v2-lab" : "/terminals", { method: "POST" });
      if (terminalLabV2) rememberV2Session(s.id);
      // 新Sessionをselect optionsへ反映してから全画面viewをmountする。
      // 先にactiveだけを変えると、遅いbrowserでは旧optionsのvalueを保持したまま
      // engine判定／session switchが一時的に食い違う。
      await qc.invalidateQueries({ queryKey: ["terminals"] });
      setActive(s.id);
    } catch (e) {
      show(e instanceof Error ? e.message : "セッション作成に失敗しました", "error");
    }
  };

  const kill = async (id: string) => {
    try {
      await api(`/terminals/${id}`, { method: "DELETE" });
      qc.invalidateQueries({ queryKey: ["terminals"] });
      if (active === id) setActive(null);
      forgetV2Session(id);
      show("セッションを終了しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "終了に失敗しました", "error");
    }
    setKilling(null);
  };

  // 接続中は全画面ターミナル（回線が切れただけなら、端末の側がつなぎ直すので閉じない）
  if (active && (ready || view?.state === "unreachable")) {
    const shared = {
      sessionId: active,
      sessions: visibleSessions,
      onSwitch: setActive,
      // オートメーション（Snippets・予約）は、手元の端末だけの機能
      onAutomation: here ? () => {
        setAutomationSession(active);
        setAutomationOpen(true);
      } : undefined,
      onExit: () => {
        setAutomationOpen(false);
        setActive(null);
        qc.invalidateQueries({ queryKey: ["terminals"] });
      },
    };
    return (
      <>
        <Suspense fallback={<div className="grid h-full place-items-center text-sm text-zinc-400">ターミナルを読み込み中...</div>}>
          {/* ▶ 実行 から来たのは常に安定版（v1）のセッション。autoRun を v2 には渡さない */}
          {terminalLabV2 && v2LabSessions.includes(active)
            ? <XtermViewV2 {...shared} />
            : <XtermView {...shared} autoRun={autoRun} onAutoRan={clearAutoRun} />}
          {automationOpen && <TerminalAutomationPanel
            sessions={data?.sessions ?? []}
            initialSessionId={automationSession}
            onClose={() => setAutomationOpen(false)}
          />}
        </Suspense>
      </>
    );
  }

  return (
    <div className="tm-root mx-auto max-w-3xl p-4 md:p-6">
      {terminalLabV2 && <div role="status" className="mb-4 rounded-xl border border-sky-200 bg-sky-50 px-4 py-3 text-xs text-sky-800 dark:border-sky-900 dark:bg-sky-950/40 dark:text-sky-300">
        Terminal V2 Labです。このtabで新規作成した検証sessionだけをV2で開き、既存sessionは常に安定版で開きます。
      </div>}
      <PageHeader title="Terminal" actions={<>
        {here && <IconButton
          label="Snippets"
          onClick={() => {
            setAutomationSession(null);
            setAutomationOpen(true);
          }}
        >
          <IconSettings />
        </IconButton>}
        {ready && <IconButton variant="primary" label={terminalLabV2 ? "V2検証セッション" : "新規セッション"} onClick={create}>
          <IconPlus />
        </IconButton>}
      </>} />
      <div className="mb-3 max-w-md empty:hidden"><MachineSwitch to="/terminal" label="端末を開く機械" /></div>
      {!ready && <MachineNotice />}

      {ready && data && !data.tmux && (
        <p className="mb-4 rounded-xl bg-amber-50 px-4 py-3 text-xs text-amber-700 dark:bg-amber-950/40 dark:text-amber-400">
          tmux が未インストールのため、セッションはバックエンド再起動で失われます。
          永続化するには <code className="font-mono select-all">{data.tmux_install ?? "sudo apt install tmux"}</code> を実行し、AONEXIS を再起動してください。
        </p>
      )}

      {/* PC（1360px〜）: 左に一覧、右に「端末の今」。枠だけ（端末の画面には触らない） */}
      {ready && <div className="tm-desk">
      <div className="tm-main">
      {isLoading ? (
        <Skeleton className="h-24" />
      ) : !data || visibleSessions.length === 0 ? (<>
        <TerminalEmpty onNew={create} label="セッションを開始" />
        <div className="tm-old-empty">
        <EmptyState actions={<button onClick={create} className={primaryButtonClass}>セッションを開始</button>}>
          アクティブなセッションはありません
        </EmptyState>
        </div>
      </>) : (
        <ul className="grid gap-2">
          {ordered.map((s, index) => (
            <li
              key={s.id}
              ref={rowRef(s.id)}
              // grid item は min-width:auto なので、min-w-0 が無いと中身の
              // min-content より縮まない。長い cwd や program 名があると
              // カードが container からはみ出し、main の overflow-x-hidden に
              // 切り取られて右端のボタンが見えなくなる。
              className={`min-w-0 rounded-2xl border bg-white p-2.5 shadow-sm transition dark:bg-zinc-900 ${
                dragging === s.id
                  ? "border-accent-400 opacity-60 dark:border-accent-500"
                  : over === index && dragging
                    ? "border-accent-300 dark:border-accent-600"
                    : "border-zinc-200 hover:border-zinc-300 dark:border-zinc-800 dark:hover:border-zinc-700"
              }`}
            >
              <div className="flex min-w-0 items-center gap-2">
                {visibleSessions.length > 1 && (
                  <button
                    type="button"
                    {...handleProps(s.id)}
                    aria-label={`${s.program || s.name}の並び順を変える`}
                    title="つまんで並べ替え（↑↓ キーでも動かせます）"
                    onKeyDown={(event) => {
                      if (event.key === "ArrowUp") { event.preventDefault(); move(s.id, index - 1); }
                      if (event.key === "ArrowDown") { event.preventDefault(); move(s.id, index + 1); }
                    }}
                    className="grid h-9 w-6 shrink-0 cursor-grab place-items-center rounded text-zinc-300 hover:text-zinc-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-500 active:cursor-grabbing dark:text-zinc-600 dark:hover:text-zinc-400"
                  >
                    <span aria-hidden="true" className="text-sm leading-none">⠿</span>
                  </button>
                )}
                <span
                  aria-hidden="true"
                  title={s.alive ? (s.workload === "running" ? "実行中" : "待機中") : "終了"}
                  className={`h-2.5 w-2.5 shrink-0 rounded-full ${s.alive ? s.workload === "running" ? `bg-blue-500 ${isRecentlyActive(s.activity_at) ? "motion-safe:animate-pulse" : ""}` : "bg-emerald-500" : "bg-red-500"}`}
                />
                <button onClick={() => setActive(s.id)} className="min-h-9 min-w-0 flex-1 text-left">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <strong className="min-w-0 truncate text-sm">{s.program || "Shell"}</strong>
                    <code className="shrink-0 text-[10px] text-zinc-400">#{s.id.slice(0, 6)}</code>
                    {s.attached && <span className="shrink-0 text-[10px] text-emerald-600 dark:text-emerald-400" title="Web client connected">●</span>}
                  </span>
                  <code className="mt-0.5 block truncate text-[11px] text-zinc-500" title={s.cwd}>{s.cwd || "N/A"}</code>
                </button>
                <div className="flex shrink-0 items-center gap-0.5">
                  {here && <button
                    type="button"
                    onClick={() => { setAutomationSession(s.id); setAutomationOpen(true); }}
                    aria-label={`${s.program || s.name}のオートメーション設定`}
                    title="オートメーション設定"
                    className="grid h-9 w-9 place-items-center rounded-full text-base hover:bg-zinc-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-500 dark:hover:bg-zinc-800"
                  >
                    <span aria-hidden="true">🔧</span>
                  </button>}
                  <button
                    type="button"
                    onClick={() => setKilling(s.id)}
                    aria-label={`${s.program || s.name}のセッションを削除`}
                    title="セッションを削除"
                    className="grid h-9 w-9 place-items-center rounded-full text-base text-red-600 hover:bg-red-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500 dark:text-red-400 dark:hover:bg-red-950/40"
                  >
                    <span aria-hidden="true">🗑️</span>
                  </button>
                  <button
                    data-terminal-connect
                    onClick={() => setActive(s.id)}
                    className="min-h-9 shrink-0 rounded-full bg-accent-50 px-3 text-xs font-semibold text-accent-700 hover:bg-accent-100 dark:bg-accent-600/15 dark:text-accent-400"
                  >
                    Connect
                  </button>
                </div>
              </div>
              <div data-terminal-session-info className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[10px] leading-4 text-zinc-500 dark:text-zinc-400">
                <WorkloadBadge session={s} />
                <span className="truncate" title={`最終活動 ${formatActivity(s.activity_at || s.created_at)}`}>{formatActivity(s.activity_at || s.created_at)}</span>
                <span aria-hidden="true">·</span>
                <span className="truncate" title={`作成 ${formatActivity(s.created_at)}`}>{s.persistent ? "tmux" : "in-memory"}</span>
              </div>
            </li>
          ))}
        </ul>
      )}
      </div>
      <TerminalSide total={visibleSessions.length} running={visibleSessions.filter((s) => s.alive && s.workload === "running").length}
        persistent={visibleSessions.filter((s) => s.persistent).length} tmux={!!data?.tmux} />
      </div>}

      {killing && (
        <ConfirmDialog
          title="セッションを終了しますか？"
          message="実行中のプロセスはすべて終了します。この操作は取り消せません。"
          confirmLabel="終了する"
          onConfirm={() => kill(killing)}
          onClose={() => setKilling(null)}
        />
      )}
      {automationOpen && <Suspense fallback={null}><TerminalAutomationPanel
        sessions={visibleSessions}
        initialSessionId={automationSession}
        onClose={() => setAutomationOpen(false)}
      /></Suspense>}
    </div>
  );
}

function WorkloadBadge({ session }: { session: TerminalSession }) {
  const running = session.alive && session.workload === "running";
  return <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-[10px] font-semibold ${!session.alive ? "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300" : running ? "bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300" : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300"}`}>
    <span className={`h-1.5 w-1.5 rounded-full ${!session.alive ? "bg-red-500" : running ? `bg-blue-500 ${isRecentlyActive(session.activity_at) ? "motion-safe:animate-pulse" : ""}` : "bg-emerald-500"}`} />
    {!session.alive ? "Exited" : running ? "Foreground active" : "Shell ready"}
  </span>;
}

function formatActivity(timestamp: number) {
  if (!timestamp) return "N/A";
  return new Date(timestamp * 1000).toLocaleString("ja-JP", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function isRecentlyActive(timestamp: number) {
  return timestamp > 0 && Date.now() / 1000 - timestamp < 10;
}
