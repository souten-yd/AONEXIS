/** 会話から頼んだ AI チームのカード（CT1・2026-11-29）。
 *
 *  利用者「AI アシスタントで色々話して、そのまま OpenCode で開発するか、AI チームに依頼するかを選べる。
 *  AI チームを選んだら、AI アシスタントで進捗・結果の説明・質疑・修正依頼ができると良い」。
 *  - 下書き: アシスタントが会話から書いた依頼書を読んで直し、「この内容で任せる」で始める（押すまで走らない）。
 *  - 走っている: 今の進み具合・チームからの質問にその場で答える・チームリーダーへ伝える。
 *  - 終わった: まとめ・「変更を説明して」（会話へ）・「直してほしいこと」（入力欄へ）。取り込みはチームの画面で。
 *  計画は docs/PLAN-nexarch-team.md「2026-11-29 会話からチームへ」。
 */
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  answerLeaderQuestion, discardTeamDraft, fetchTeams, noteLeader, startTeamDraft, stopLeader, type Team,
} from "../../api/commander";
import { primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { useToasts } from "../../stores";
import { IconCommander } from "../../navigation";
import { TeamWorkChip } from "./workKinds";

/** ＋の Nexarch のトグルの状態（会話ごと・この端末で覚える）。 */
const TEAM_MODE_KEY = "cd-chat-team-mode";
export function loadTeamMode(conversationId: string): boolean {
  try { return Boolean((JSON.parse(localStorage.getItem(TEAM_MODE_KEY) || "{}") as Record<string, boolean>)[conversationId]); }
  catch { return false; }
}
export function saveTeamMode(conversationId: string, on: boolean): void {
  try {
    const all = JSON.parse(localStorage.getItem(TEAM_MODE_KEY) || "{}") as Record<string, boolean>;
    if (on) all[conversationId] = true; else delete all[conversationId];
    const keys = Object.keys(all).slice(-200);
    localStorage.setItem(TEAM_MODE_KEY, JSON.stringify(Object.fromEntries(keys.map((k) => [k, true]))));
  } catch { /* 覚えられなくても、この画面では効く */ }
}

const RUNNING_KINDS = ["progress", "integrate", "delegate", "checks", "resume", "decision", "ask", "answer", "note"];

type Phase = "draft" | "running" | "finished" | "idle";

function phaseOf(team: Team): Phase {
  if (team.draft) return "draft";
  const status = team.leader_run?.status;
  if (status === "running") return "running";
  if (status) return "finished";
  return "idle";
}

function lastProgress(team: Team): string {
  const row = [...(team.timeline ?? [])].reverse().find((r) => RUNNING_KINDS.includes(r.kind));
  return row?.text ?? "";
}

const OUTCOME: Record<string, string> = {
  done: "終わりました", blocked: "止まりました（続けられません）", failed: "失敗しました", stopped: "止めました",
};

export function ConversationTeams({ conversationId, onAsk, onDraftInput }: {
  conversationId: string;
  /** 会話へそのまま送る（説明を頼む） */
  onAsk: (text: string) => void;
  /** 入力欄に下書きを入れる（利用者が続きを書いて送る） */
  onDraftInput: (text: string) => void;
}) {
  const { data } = useQuery({
    queryKey: ["commander-teams"], queryFn: fetchTeams, refetchInterval: 15_000, retry: false,
    enabled: Boolean(conversationId),
  });
  const [showAll, setShowAll] = useState(false);
  const show = useToasts((s) => s.show);
  const mine = (data ?? []).filter((t) => t.origin?.conversation_id === conversationId)
    .sort((a, b) => a.created_at - b.created_at);
  // 会話を開いている間の出来事（CT2・2026-11-29）: 新しい質問・終わりを知らせ、その札を開く。
  // 最初に読んだときの状態は知らせない（開き直すたびに鳴らない）。
  const seen = useRef<Map<string, string> | null>(null);
  const [opened, setOpened] = useState<Record<string, number>>({});
  const signature = mine.map((t) => `${t.id}:${phaseOf(t)}:${(t.questions ?? []).filter((q) => q.answer === null).map((q) => q.id).join(",")}`).join("|");
  useEffect(() => {
    const now = new Map(mine.map((t) => [t.id, `${phaseOf(t)}:${(t.questions ?? []).filter((q) => q.answer === null).map((q) => q.id).join(",")}`]));
    const before = seen.current;
    seen.current = now;
    if (!before) return;
    for (const team of mine) {
      const prev = before.get(team.id);
      if (prev === undefined) continue;
      const [prevPhase, prevQs] = prev.split(":");
      const pending = (team.questions ?? []).filter((q) => q.answer === null && !prevQs.split(",").includes(q.id));
      if (pending.length) {
        show(`AI チーム「${team.name}」から質問があります`, "info");
        setOpened((o) => ({ ...o, [team.id]: Date.now() }));
      } else if (prevPhase === "running" && phaseOf(team) === "finished") {
        show(`AI チーム「${team.name}」が${team.leader_run?.status === "done" ? "終わりました" : "止まりました"}`, "info");
        setOpened((o) => ({ ...o, [team.id]: Date.now() }));
      }
    }
    // signature が変わったときだけ（mine は毎回新しい配列）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);
  if (!mine.length) return null;
  // 下書き・走っているものは必ず出す。終わったものは最新の 1 件だけ（ほかは「ほか N 件」）
  const live = mine.filter((t) => ["draft", "running"].includes(phaseOf(t)));
  const done = mine.filter((t) => !["draft", "running"].includes(phaseOf(t)));
  const shownDone = showAll ? done : done.slice(-1);
  const hidden = done.length - shownDone.length;
  return (
    <div data-conversation-teams className="mb-2 grid gap-2">
      {hidden > 0 && (
        <button type="button" onClick={() => setShowAll(true)} className="justify-self-start text-xs font-medium text-zinc-500 underline">
          この会話のチーム ほか {hidden} 件
        </button>
      )}
      {[...shownDone, ...live].map((team) => (
        <TeamCard key={team.id} team={team} onAsk={onAsk} onDraftInput={onDraftInput} openAt={opened[team.id] ?? 0} />
      ))}
    </div>
  );
}

const LINK = "text-xs font-semibold text-accent-700 underline dark:text-accent-300";

/** 1 行の札（状態・質問の数・仕事の数）。たたんだ行に出す。 */
function chipOf(team: Team): { text: string; tone: string } {
  const phase = phaseOf(team);
  const pending = (team.questions ?? []).filter((q) => q.answer === null).length;
  if (phase === "draft") return { text: "確認待ち", tone: "bg-accent-100 text-accent-800 dark:bg-accent-950/60 dark:text-accent-200" };
  if (pending) return { text: `質問 ${pending}`, tone: "bg-amber-100 text-amber-900 dark:bg-amber-950/60 dark:text-amber-100" };
  if (phase === "running") {
    const tasks = (team.tasks ?? []).filter((t) => t.status !== "dropped");
    const done = tasks.filter((t) => t.status === "done").length;
    return { text: tasks.length ? `進行中 ${done}/${tasks.length}` : "進行中", tone: "bg-sky-100 text-sky-900 dark:bg-sky-950/60 dark:text-sky-100" };
  }
  const status = team.leader_run?.status;
  return status === "done"
    ? { text: team.result?.landed ? "取り込み済み" : "終わった", tone: "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/60 dark:text-emerald-100" }
    : { text: "止まった", tone: "bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-200" };
}

function TeamCard({ team, onAsk, onDraftInput, openAt = 0 }: {
  team: Team; onAsk: (text: string) => void; onDraftInput: (text: string) => void;
  /** 新しい質問・終わりで開いた時刻（変わったら開く） */
  openAt?: number;
}) {
  // 既定はたたむ（320px で会話が隠れないように）。開閉はこの端末で覚えない（質問・下書きは札で気づける）
  const [open, setOpen] = useState(false);
  useEffect(() => { if (openAt) setOpen(true); }, [openAt]);
  const chip = chipOf(team);
  const phase = phaseOf(team);
  return (
    <section data-conversation-team={team.id} data-team-phase={phase}
      className={`rounded-2xl border bg-white text-sm shadow-sm dark:bg-zinc-900 ${chip.text.startsWith("質問") ? "border-amber-300 dark:border-amber-700" : phase === "draft" ? "border-accent-300 dark:border-accent-700" : "border-zinc-200 dark:border-zinc-700"}`}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} data-conversation-team-toggle
        className="flex min-h-11 w-full items-center gap-2 rounded-2xl px-3 py-2 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40">
        {phase === "running" && <span className="inline-block h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent-500" aria-hidden />}
        <TeamWorkChip icon={<IconCommander />} />
        <span className="min-w-0 flex-1 truncate font-semibold">{team.name}</span>
        <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${chip.tone}`}>{chip.text}</span>
        <span className={`shrink-0 text-xs text-zinc-400 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden>▾</span>
      </button>
      {open && <div className="px-3 pb-3"><TeamBody team={team} onAsk={onAsk} onDraftInput={onDraftInput} /></div>}
    </section>
  );
}

function TeamBody({ team, onAsk, onDraftInput }: { team: Team; onAsk: (text: string) => void; onDraftInput: (text: string) => void }) {
  const phase = phaseOf(team);
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [busy, setBusy] = useState(false);
  const refresh = () => void qc.invalidateQueries({ queryKey: ["commander-teams"] });
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await fn(); show(done); refresh(); } catch (e) {
      show(e instanceof Error ? e.message : "操作できませんでした", "error");
    } finally { setBusy(false); }
  };
  const teamLink = `/commander?view=team&team=${encodeURIComponent(team.id)}`;
  const label = `チーム「${team.name}」（${team.id}）`;
  if (phase === "draft") return <DraftCard team={team} busy={busy} act={act} />;
  const pending = (team.questions ?? []).filter((q) => q.answer === null);
  const tasks = (team.tasks ?? []).filter((t) => t.status !== "dropped");
  const doneTasks = tasks.filter((t) => t.status === "done").length;
  return (
    <div data-conversation-team-body>
      <p className="text-xs text-zinc-600 dark:text-zinc-300" role="status">
        {phase === "running"
          ? <>進めています{tasks.length ? `・仕事 ${doneTasks}/${tasks.length} 済み` : ""}{lastProgress(team) ? `・${lastProgress(team).slice(0, 120)}` : ""}</>
          : OUTCOME[team.leader_run?.status ?? ""] ?? "止まっています"}
      </p>
      {phase === "finished" && team.result?.summary && (
        <p className="mt-1.5 line-clamp-4 whitespace-pre-wrap break-words text-xs text-zinc-700 dark:text-zinc-200">{team.result.summary}</p>
      )}
      {pending.map((q) => <QuestionRow key={q.id} team={team} questionId={q.id} question={q.question} options={q.options ?? []} />)}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
        {phase === "running" ? (
          <>
            <button type="button" className={LINK} onClick={() => onAsk(`${label}の進み具合を説明してください。`)}>進み具合を説明して</button>
            <NoteButton team={team} />
            <button type="button" disabled={busy} className="text-xs font-semibold text-red-600 underline disabled:opacity-50 dark:text-red-400"
              onClick={() => void act(() => stopLeader(team.id), "チームを止めました")}>止める</button>
          </>
        ) : (
          <>
            <button type="button" className={LINK} onClick={() => onAsk(`${label}の結果と、何を変えたか（変更したファイルと要点）を説明してください。`)}>変更を説明して</button>
            <button type="button" className={LINK} onClick={() => onDraftInput(`${label}に、続けて直してほしいこと: `)}>直してほしいこと</button>
            {!team.result?.landed && <Link to={teamLink} className={LINK}>チームの画面で取り込む</Link>}
          </>
        )}
        <Link to={teamLink} className={`${LINK} ml-auto`}>チームの画面</Link>
      </div>
    </div>
  );
}

function DraftCard({ team, busy, act }: { team: Team; busy: boolean; act: (fn: () => Promise<unknown>, done: string) => Promise<void> }) {
  const original = team.draft?.text ?? "";
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(original);
  const edited = text.trim() !== original.trim();
  return (
    <div data-conversation-team-body>
      <p className="text-xs text-zinc-600 dark:text-zinc-300">
        この会話から AI アシスタントが書きました。読んで直してから任せてください。押すまでチームは動きません。
      </p>
      {editing ? (
        <>
          <label htmlFor={`draft-${team.id}`} className="sr-only">依頼書</label>
          <textarea id={`draft-${team.id}`} value={text} onChange={(e) => setText(e.target.value)} rows={10} maxLength={20000}
            className="mt-2 w-full rounded-lg border border-zinc-300 bg-white p-2 font-mono text-xs leading-relaxed dark:border-zinc-600 dark:bg-zinc-950" />
        </>
      ) : (
        <div className="mt-2 max-h-56 overflow-auto break-words rounded-lg bg-zinc-50 p-2 text-xs leading-relaxed dark:bg-zinc-950"
          data-team-draft-text>
          {text.split("\n").map((line, i) => line.startsWith("## ")
            ? <p key={i} className="mt-1.5 font-semibold first:mt-0">{line.slice(3)}</p>
            : <p key={i} className="whitespace-pre-wrap">{line || "\u00a0"}</p>)}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
        <button type="button" disabled={busy} className="mr-auto text-xs font-semibold text-zinc-600 underline dark:text-zinc-300"
          onClick={() => setEditing((v) => !v)}>{editing ? "直し終える" : "直す"}</button>
        <button type="button" disabled={busy} className={secondaryButtonClass}
          onClick={() => void act(() => discardTeamDraft(team.id), "依頼をやめました")}>やめる</button>
        <button type="button" disabled={busy || !text.trim()} className={primaryButtonClass} data-team-draft-start
          onClick={() => void act(() => startTeamDraft(team.id, edited ? text : ""), "AI チームに任せました")}>この内容で任せる</button>
      </div>
    </div>
  );
}

function QuestionRow({ team, questionId, question, options }: { team: Team; questionId: string; question: string; options: string[] }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async (value: string) => {
    if (!value.trim()) return;
    setBusy(true);
    try {
      await answerLeaderQuestion(team.id, questionId, value.trim());
      show("答えました");
      setAnswer("");
      void qc.invalidateQueries({ queryKey: ["commander-teams"] });
    } catch (e) { show(e instanceof Error ? e.message : "答えられませんでした", "error"); } finally { setBusy(false); }
  };
  return (
    <div data-conversation-team-question={questionId} className="mt-2 rounded-xl bg-amber-50 p-2 dark:bg-amber-950/40">
      <p className="text-xs font-semibold text-amber-900 dark:text-amber-100">チームからの質問</p>
      <p className="mt-0.5 whitespace-pre-wrap break-words text-xs">{question}</p>
      {options.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {options.map((o) => (
            <button key={o} type="button" disabled={busy} onClick={() => void send(o)} className={secondaryButtonClass}>{o}</button>
          ))}
        </div>
      )}
      <div className="mt-1.5 flex gap-1.5">
        <label htmlFor={`answer-${team.id}-${questionId}`} className="sr-only">答え</label>
        <input id={`answer-${team.id}-${questionId}`} value={answer} onChange={(e) => setAnswer(e.target.value)} maxLength={4000}
          placeholder="答えを書く" className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs dark:border-zinc-600 dark:bg-zinc-950"
          onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) void send(answer); }} />
        <button type="button" disabled={busy || !answer.trim()} onClick={() => void send(answer)} className={primaryButtonClass}>答える</button>
      </div>
    </div>
  );
}

function NoteButton({ team }: { team: Team }) {
  const show = useToasts((s) => s.show);
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  if (!open) return <button type="button" className={LINK} onClick={() => setOpen(true)}>チームリーダーに伝える</button>;
  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try { await noteLeader(team.id, text.trim()); show("チームリーダーへ伝えました"); setText(""); setOpen(false); }
    catch (e) { show(e instanceof Error ? e.message : "伝えられませんでした", "error"); } finally { setBusy(false); }
  };
  return (
    <div className="flex w-full gap-1.5" data-conversation-team-note>
      <label htmlFor={`note-${team.id}`} className="sr-only">チームリーダーに伝える</label>
      <input id={`note-${team.id}`} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} autoFocus
        placeholder="指示・直してほしい点" className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs dark:border-zinc-600 dark:bg-zinc-950"
        onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) void send(); }} />
      <button type="button" disabled={busy || !text.trim()} onClick={() => void send()} className={primaryButtonClass}>伝える</button>
      <button type="button" onClick={() => setOpen(false)} className={secondaryButtonClass}>やめる</button>
    </div>
  );
}
