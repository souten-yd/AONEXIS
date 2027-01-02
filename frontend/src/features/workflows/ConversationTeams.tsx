/** 会話から頼んだ AI チームのカード（CT1・2026-11-29 → 全操作を会話で・2026-12-20）。
 *
 *  利用者「AI アシスタントで色々話して、そのまま OpenCode で開発するか、AI チームに依頼するかを選べる」（11/29）
 *  「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で。最終的にはネクサークで設定すれば良いが、
 *   基本は AI アシスタントで始めたらそこと同期してほしい」（12/20）。
 *  - 閉じた状態は 2 行（チーム名・状態の札・最新の 1 行）。開くと操作が出る。会話の流れには行を足さない。
 *  - 人の判断が要る物（質問・リーダー停止・仕事の停止・下書きの確認待ち・取り込み待ち）があるカードを上に並べ、
 *    閉じた状態にその件の一文と、答えられる物（選択肢のある質問・下書きの「任せる」）のボタンを出す（開かずに済む）。
 *    全体の件数は上の行の Nexarch の印（WaitingTeams）だけで、会話には束ねの箱を置かない。
 *    進行の行・担い手の報告・引き継ぎは流さず、カードの最新の 1 行と「Nexarch で開く」に留める。
 *  - 操作は AI アシスタントの道具と同じ能力: 答える・伝える・止める・再開・やり直す/外す・取り込む・閉じる。
 *    取り込む・閉じるは道具と同じ 2 段の確認。どれも Nexarch の画面と同じ API（同じ関数）で、正本は teams.json。
 *  - 読み取りは一覧の要約（ETag・304）。動いている・待ちがあるときは短め、無いときは長めの間隔で取り直す。SSE は使わない。
 *  - 下書きを作っている間は、札が出る場所に「下書きを作っています」を出す（返事が「上のカード」と言う前から、場所が分かる）。
 *  計画は docs/PLAN-nexarch-team.md「2026-11-29 会話からチームへ」「2026-12-20 AI アシスタントで全ての制御」。
 */
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  answerLeaderQuestion, askLeader, closeTeam, discardTeamDraft, dropTask, fetchTeamsSummary, landTeam, noteLeader, redoTask,
  resumeLeader, startTeamDraft, stopLeader, type RoomAttention, type Team,
} from "../../api/commander";
import { primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { useToasts } from "../../stores";
import { IconCommander } from "../../navigation";
import { MachineSelect, RemoteNote, remoteLine, useMachineChoice, waitsToStop } from "../commander/TeamMachine";
import { TeamWorkChip } from "./workKinds";

/** 取り直しの間隔（ミリ秒）。ほかの機械へ渡している・起こしている間は 2 秒、そこで動いている間は 5 秒（切れた事に気づくため）、
 *  待ちがあるとき 8 秒、無いとき 20 秒（要約は ETag で変わらなければ 304）。 */
const POLL_STARTING_MS = 2_000;
const POLL_FAR_MS = 5_000;
export const POLL_WAITING_MS = 8_000;
export const POLL_QUIET_MS = 20_000;

type Phase = "draft" | "running" | "finished" | "idle";
const attentionOf = (team: Team): RoomAttention[] => team.room?.attention ?? [];
const pendingOf = (team: Team) => attentionOf(team).filter((a): a is Extract<RoomAttention, { kind: "question" }> => a.kind === "question");

function phaseOf(team: Team): Phase {
  const room = team.room;
  if (attentionOf(team).some((a) => a.kind === "draft") || room?.draft) return "draft";
  if (room?.leader_status === "running") return "running";
  if (room?.leader_status) return "finished";
  return "idle";
}

function pollOf(team: Team): number {
  if (team.remote && phaseOf(team) === "running") return team.remote.step === "running" ? POLL_FAR_MS : POLL_STARTING_MS;
  return attentionOf(team).length ? POLL_WAITING_MS : POLL_QUIET_MS;
}

const OUTCOME: Record<string, string> = {
  done: "終わりました", blocked: "止まりました（続けられません）", failed: "失敗しました", stopped: "止めました",
};

const ORDER: RoomAttention["kind"][] = ["question", "stopped", "stuck", "land", "draft"];

function waitSignature(team: Team): string {
  return attentionOf(team).map((a) => `${a.kind}:${"id" in a ? a.id : "task" in a ? a.task : ""}`).sort().join(",");
}

export function ConversationTeams({ conversationId, drafting = "", talks = true, onAsk, onDraftInput }: {
  conversationId: string;
  /** 下書きを作っている間の様子（作っていなければ空） */
  drafting?: string;
  /** 会話のアシスタントがチームの道具を使えるか。使えない機械（OpenCode が動かない）では、頼みごともカードから直接送る */
  talks?: boolean;
  /** 会話へそのまま送る（説明を頼む） */
  onAsk: (text: string) => void;
  /** 入力欄に下書きを入れる（利用者が続きを書いて送る） */
  onDraftInput: (text: string) => void;
}) {
  const { data } = useQuery({
    queryKey: ["commander-teams", "summary"], queryFn: fetchTeamsSummary, retry: false, enabled: Boolean(conversationId),
    refetchIntervalInBackground: false,
    refetchInterval: (query) => Math.min(POLL_QUIET_MS, ...(query.state.data ?? []).filter((t) => t.room?.conversation_id === conversationId).map(pollOf)),
  });
  const [showAll, setShowAll] = useState(false);
  const show = useToasts((s) => s.show);
  const mine = (data ?? []).filter((t) => t.room?.conversation_id === conversationId)
    .sort((a, b) => a.created_at - b.created_at);
  // 会話を開いている間の出来事: 新しく人を待つ物が出たら知らせ、その札を開く。終わったときも 1 回。
  // 最初に読んだときの状態は知らせない（開き直すたびに鳴らない）。
  const seen = useRef<Map<string, { phase: Phase; wait: string[] }> | null>(null);
  const [opened, setOpened] = useState<Record<string, number>>({});
  const signature = mine.map((t) => `${t.id}:${phaseOf(t)}:${waitSignature(t)}`).join("|");
  useEffect(() => {
    const now = new Map(mine.map((t) => [t.id, { phase: phaseOf(t), wait: waitSignature(t).split(",").filter(Boolean) }]));
    const before = seen.current;
    seen.current = now;
    if (!before) return;
    for (const team of mine) {
      const prev = before.get(team.id);
      if (!prev) continue;
      const fresh = attentionOf(team).filter((a) => a.kind !== "draft" && !prev.wait.includes(`${a.kind}:${"id" in a ? a.id : "task" in a ? a.task : ""}`));
      const first = ORDER.map((k) => fresh.find((a) => a.kind === k)).find(Boolean);
      const text = first?.kind === "question" ? "から質問があります" : first?.kind === "stopped" ? "のチームリーダーが止まりました"
        : first?.kind === "stuck" ? "の仕事が止まっています" : first?.kind === "land" ? "が終わりました（取り込み待ち）" : "";
      if (text) {
        show(`AI チーム「${team.name}」${text}`, "info");
        setOpened((o) => ({ ...o, [team.id]: Date.now() }));
      } else if (prev.phase === "running" && phaseOf(team) === "finished") {
        show(`AI チーム「${team.name}」が${team.room?.leader_status === "done" ? "終わりました" : "止まりました"}`, "info");
        setOpened((o) => ({ ...o, [team.id]: Date.now() }));
      }
    }
    // signature が変わったときだけ（mine は毎回新しい配列）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);
  if (!mine.length && !drafting) return null;
  // 下書き・走っているものは必ず出す。終わったものは最新の 1 件だけ（ほかは「ほか N 件」）
  const live = mine.filter((t) => ["draft", "running"].includes(phaseOf(t)));
  const done = mine.filter((t) => !["draft", "running"].includes(phaseOf(t)));
  const shownDone = showAll ? done : done.slice(-1);
  // 終わっていても人を待っている（取り込み待ち・止まった）チームは隠さない
  const needing = done.filter((t) => !shownDone.includes(t) && attentionOf(t).length);
  // 判断待ちのあるカードを上に（全体の件数は上の行の Nexarch の印だけ。ここでは束ねない）
  const all = [...shownDone, ...needing, ...live];
  const shown = [...all.filter((t) => attentionOf(t).length), ...all.filter((t) => !attentionOf(t).length)];
  const hidden = done.length - shownDone.length - needing.length;
  return (
    <div data-conversation-teams className="mb-2 grid grid-cols-[minmax(0,1fr)] gap-2">
      {hidden > 0 && (
        <button type="button" onClick={() => setShowAll(true)} className="justify-self-start text-xs font-medium text-zinc-500 underline">
          この会話のチーム ほか {hidden} 件
        </button>
      )}
      {shown.map((team) => (
        <TeamCard key={team.id} team={team} talks={talks} onAsk={onAsk} onDraftInput={onDraftInput} openAt={opened[team.id] ?? 0} />
      ))}
      {drafting && (
        <p data-team-drafting role="status" className="flex min-h-11 items-center gap-2 rounded-2xl border border-accent-300 bg-white px-3 py-2 text-sm shadow-sm dark:border-accent-700 dark:bg-zinc-900">
          <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent-500" aria-hidden />
          <TeamWorkChip icon={<IconCommander />} />
          <span className="min-w-0 flex-1 break-words">{drafting}</span>
        </p>
      )}
    </div>
  );
}

const LINK = "text-xs font-semibold text-accent-700 underline dark:text-accent-300";
const DANGER = "text-xs font-semibold text-red-600 underline disabled:opacity-50 dark:text-red-400";
/** 押しやすさ（320px の指）: 小さな文字のリンクでも縦 44px 以上の当たりを持たせる */
const HIT = "inline-flex min-h-11 items-center";

/** 1 行の札（状態・待ちの種類）。たたんだ行に出す。待ちの種類が状態より優先。 */
function chipOf(team: Team): { text: string; tone: string } {
  const phase = phaseOf(team);
  const waits = attentionOf(team);
  const amber = "bg-amber-100 text-amber-900 dark:bg-amber-950/60 dark:text-amber-100";
  const red = "bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-200";
  if (team.remote?.stopping && phase === "running") return { text: "止めます", tone: amber };
  if (team.remote?.lost && phase === "running") return { text: "つながりません", tone: amber };
  if (phase === "draft") return { text: "確認待ち", tone: "bg-accent-100 text-accent-800 dark:bg-accent-950/60 dark:text-accent-200" };
  const pending = pendingOf(team).length;
  if (pending) return { text: `質問 ${pending}`, tone: amber };
  if (waits.some((a) => a.kind === "stopped")) return { text: "止まった", tone: red };
  const stuck = waits.filter((a) => a.kind === "stuck").length;
  if (stuck) return { text: `仕事の停止 ${stuck}`, tone: amber };
  if (waits.some((a) => a.kind === "land")) return { text: "取り込み待ち", tone: amber };
  if (phase === "running") {
    const { done, total } = team.room?.progress ?? { done: 0, total: 0 };
    return { text: total ? `進行中 ${done}/${total}` : "進行中", tone: "bg-sky-100 text-sky-900 dark:bg-sky-950/60 dark:text-sky-100" };
  }
  const status = team.room?.leader_status;
  return status === "done"
    ? { text: team.room?.landed ? "取り込み済み" : "終わった", tone: "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/60 dark:text-emerald-100" }
    : { text: "止まった", tone: red };
}

/** たたんだカードの 2 行目: いま一番知りたい 1 行（つながらない・渡している途中 → 待ちの内容 → 最新の動き → 結果の要約）。 */
function secondLine(team: Team): string {
  if (team.remote && phaseOf(team) === "running" && (team.remote.lost || team.remote.stopping || team.remote.step !== "running")) return remoteLine(team);
  const first = ORDER.map((k) => attentionOf(team).find((a) => a.kind === k)).find(Boolean);
  if (first && first.kind !== "draft" && "text" in first && first.text) return first.text;
  if (first?.kind === "draft" && team.room?.draft_error) return team.room.draft_error;
  return team.room?.last || team.room?.summary || "";
}

function TeamCard({ team, talks, onAsk, onDraftInput, openAt = 0 }: {
  team: Team; talks: boolean; onAsk: (text: string) => void; onDraftInput: (text: string) => void;
  /** 新しい待ち・終わりで開いた時刻（変わったら開く） */
  openAt?: number;
}) {
  // 既定はたたむ（320px で会話が隠れないように）。開閉はこの端末で覚えない
  const [open, setOpen] = useState(false);
  useEffect(() => { if (openAt) setOpen(true); }, [openAt]);
  const chip = chipOf(team);
  const phase = phaseOf(team);
  const waiting = attentionOf(team).some((a) => a.kind !== "draft");
  const line = secondLine(team);
  return (
    <section data-conversation-team={team.id} data-team-phase={phase} data-team-state={team.room?.state}
      className={`rounded-2xl border bg-white text-sm shadow-sm dark:bg-zinc-900 ${waiting ? "border-amber-300 dark:border-amber-700" : phase === "draft" ? "border-accent-300 dark:border-accent-700" : "border-zinc-200 dark:border-zinc-700"}`}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} data-conversation-team-toggle
        className="block min-h-11 w-full rounded-2xl px-3 py-2 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40">
        <span className="flex items-center gap-2">
          {phase === "running" && <span className="inline-block h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent-500" aria-hidden />}
          <TeamWorkChip icon={<IconCommander />} />
          <span className="min-w-0 flex-1 truncate font-semibold">{team.name}</span>
          <span data-team-chip className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${chip.tone}`}>{chip.text}</span>
          <span className={`shrink-0 text-xs text-zinc-400 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden>▾</span>
        </span>
        {!open && line && <span data-team-last className="mt-0.5 block truncate text-xs text-zinc-500 dark:text-zinc-400">{line}</span>}
      </button>
      {!open && <QuickActions team={team} />}
      {open && <div className="px-3 pb-3"><TeamBody team={team} talks={talks} onAsk={onAsk} onDraftInput={onDraftInput} /></div>}
    </section>
  );
}

/** 閉じたままでできる返事: 選択肢のある質問のボタン・下書きの「この内容で任せる」。開かずに済む。 */
function QuickActions({ team }: { team: Team }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [busy, setBusy] = useState(false);
  const q = pendingOf(team).find((x) => x.options.length > 0 && x.options.length <= 4);
  const isDraft = phaseOf(team) === "draft";
  const machine = useMachineChoice(Boolean(team.room?.local_only), team.room?.draft_machine);
  if (!q && !isDraft) return null;
  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await fn(); show(done); void qc.invalidateQueries({ queryKey: ["commander-teams"] }); }
    catch (e) { show(e instanceof Error ? e.message : "操作できませんでした", "error"); } finally { setBusy(false); }
  };
  return (
    <div data-conversation-team-quick className="flex flex-wrap gap-1.5 px-3 pb-2.5">
      {q?.options.map((o) => (
        <button key={o} type="button" disabled={busy} className={secondaryButtonClass} data-team-quick-option
          onClick={() => void run(() => answerLeaderQuestion(team.id, q.id, o), "答えました")}>{o}</button>
      ))}
      {isDraft && (
        <button type="button" disabled={busy} className={primaryButtonClass} data-team-quick-start
          onClick={() => void run(() => startTeamDraft(team.id, "", machine.value), "AI チームに任せました")}>この内容で任せる{machine.name && `（${machine.name}）`}</button>
      )}
    </div>
  );
}

function TeamBody({ team, talks, onAsk, onDraftInput }: { team: Team; talks: boolean; onAsk: (text: string) => void; onDraftInput: (text: string) => void }) {
  const phase = phaseOf(team);
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [busy, setBusy] = useState(false);
  const refresh = () => void qc.invalidateQueries({ queryKey: ["commander-teams"] });
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { const said = await fn(); show(typeof said === "string" && said ? said : done); refresh(); } catch (e) {
      show(e instanceof Error ? e.message : "操作できませんでした", "error");
    } finally { setBusy(false); }
  };
  const teamLink = `/commander?view=team&team=${encodeURIComponent(team.id)}`;
  const label = `チーム「${team.name}」（${team.id}）`;
  const [noting, setNoting] = useState(false);
  if (phase === "draft") return <DraftCard team={team} busy={busy} act={act} />;
  const room = team.room;
  const waits = attentionOf(team);
  const status = room?.leader_status ?? "";
  const stopped = waits.find((a) => a.kind === "stopped");
  const stuck = waits.filter((a): a is Extract<RoomAttention, { kind: "stuck" }> => a.kind === "stuck");
  const land = waits.find((a): a is Extract<RoomAttention, { kind: "land" }> => a.kind === "land");
  const waiting = waitsToStop(team);                 // 止めると決めて、相手の機械が起きるのを待っている
  const canResume = waiting || (phase !== "running" && ["failed", "blocked", "stopped"].includes(status));
  return (
    <div data-conversation-team-body>
      <p className="text-xs text-zinc-600 dark:text-zinc-300" role="status">
        {phase === "running"
          ? waiting ? "まだ止まっていません" : <>進めています{room?.progress.total ? `・仕事 ${room.progress.done}/${room.progress.total} 済み` : ""}{room?.last ? `・${room.last}` : ""}</>
          : OUTCOME[status] ?? "止まっています"}
      </p>
      <RemoteNote team={team} className="mt-1" />
      {phase === "finished" && room?.summary && (
        <p className="mt-1.5 line-clamp-4 whitespace-pre-wrap break-words text-xs text-zinc-700 dark:text-zinc-200">{room.summary}</p>
      )}
      {pendingOf(team).map((q) => <QuestionRow key={q.id} team={team} questionId={q.id} question={q.text} options={q.options} />)}
      {stopped && stopped.kind === "stopped" && (
        <div data-conversation-team-stopped className="mt-2 rounded-xl bg-red-50 p-2 text-xs dark:bg-red-950/40">
          <p className="font-semibold text-red-800 dark:text-red-200">チームリーダーが止まりました</p>
          {stopped.text && <p className="mt-0.5 whitespace-pre-wrap break-words">{stopped.text}</p>}
        </div>
      )}
      {stuck.map((s) => <StuckRow key={s.task} team={team} item={s} />)}
      {land && <LandRow team={team} item={land} />}
      <div className="relative mt-1 flex flex-wrap items-center gap-x-3 gap-y-0">
        {phase === "running" && !waiting ? (
          <button type="button" disabled={busy} className={`${DANGER} ${HIT}`}
            onClick={() => void act(() => stopLeader(team.id), "チームを止めました")}>止める</button>
        ) : (
          <>
            {canResume && <button type="button" disabled={busy} className={`${LINK} ${HIT}`} data-team-resume
              onClick={() => void act(() => resumeLeader(team.id), "続きから進めます")}>再開</button>}
            {!waiting && !room?.landed && <CloseButton team={team} />}
          </>
        )}
        {!talks ? <button type="button" className={`${LINK} ${HIT}`} data-team-tell onClick={() => setNoting(true)}>{phase === "running" ? "伝える" : "直してほしいこと"}</button>
        : <MoreMenu items={phase === "running"
          ? [{ label: "進み具合を説明して", run: () => onAsk(`${label}の進み具合を説明してください。`) },
             { label: "チームリーダーに伝える", run: () => setNoting(true) }]
          : [{ label: "変更を説明して", run: () => onAsk(`${label}の結果と、何を変えたか（変更したファイルと要点）を説明してください。`) },
             { label: "直してほしいこと", run: () => onDraftInput(`${label}に、続けて直してほしいこと: `) }]} />}
        <Link to={teamLink} className={`${LINK} ${HIT} ml-auto`}>Nexarch で開く</Link>
      </div>
      {noting && (phase === "running" || !talks) && <NoteInput team={team} request={phase !== "running"} onClose={() => setNoting(false)} />}
    </div>
  );
}

/** 説明・伝言などの副の操作をまとめる「…」のメニュー（主な操作を前に出すため）。 */
function MoreMenu({ items }: { items: { label: string; run: () => void }[] }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="inline-block">
      <button type="button" aria-label="そのほかの操作" aria-expanded={open} aria-haspopup="menu" data-team-more
        className="grid min-h-11 min-w-11 place-items-center rounded-lg text-base font-bold text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800"
        onClick={() => setOpen((v) => !v)}>…</button>
      {open && (
        <div role="menu" className="absolute left-0 top-full z-20 mt-1 w-56 max-w-full rounded-xl border border-zinc-200 bg-white p-1 shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
          {items.map((it) => (
            <button key={it.label} type="button" role="menuitem" className="block min-h-11 w-full rounded-lg px-3 text-left text-xs font-semibold hover:bg-zinc-100 dark:hover:bg-zinc-800"
              onClick={() => { setOpen(false); it.run(); }}>{it.label}</button>
          ))}
        </div>
      )}
    </span>
  );
}

/** 2 段の確認つきのボタン（道具の confirmed_by_user と同じ。1 回目は内容を見せるだけで何も変えない）。 */
function Confirm({ trigger, title, detail, confirmLabel, danger, disabled, onConfirm, testId }: {
  trigger: string; title: string; detail?: string; confirmLabel: string; danger?: boolean; disabled?: boolean;
  onConfirm: () => Promise<void>; testId: string;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!asking) {
    return <button type="button" disabled={disabled} className={`${danger ? DANGER : LINK} ${HIT}`} data-team-confirm={testId}
      onClick={() => setAsking(true)}>{trigger}</button>;
  }
  return (
    <div className="mt-1 w-full rounded-xl bg-zinc-100 p-2 text-xs dark:bg-zinc-800" data-team-confirm-panel={testId} role="alertdialog" aria-label={title}>
      <p className="font-semibold">{title}</p>
      {detail && <p className="mt-0.5 whitespace-pre-wrap break-words text-zinc-600 dark:text-zinc-300">{detail}</p>}
      <div className="mt-1.5 flex justify-end gap-2">
        <button type="button" disabled={busy} className={secondaryButtonClass} onClick={() => setAsking(false)}>やめる</button>
        <button type="button" disabled={busy} className={primaryButtonClass} data-team-confirm-go={testId}
          onClick={() => { setBusy(true); void onConfirm().then(() => setAsking(false), () => undefined).finally(() => setBusy(false)); }}>{confirmLabel}</button>
      </div>
    </div>
  );
}

function useTeamAction() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  return async (fn: () => Promise<unknown>, done: string) => {
    try { await fn(); show(done); void qc.invalidateQueries({ queryKey: ["commander-teams"] }); }
    catch (e) { show(e instanceof Error ? e.message : "操作できませんでした", "error"); throw e; }
  };
}

function LandRow({ team, item }: { team: Team; item: Extract<RoomAttention, { kind: "land" }> }) {
  const run = useTeamAction();
  const checks = item.checks === "passed" ? "確認は通っています" : item.checks ? `確認の結果: ${item.checks}` : "確認はまだです";
  return (
    <div data-conversation-team-land className="mt-2 rounded-xl bg-amber-50 p-2 dark:bg-amber-950/40">
      <p className="text-xs font-semibold text-amber-900 dark:text-amber-100">取り込み待ち</p>
      <p className="mt-0.5 text-xs">{item.changes} 件の変更・{checks}</p>
      <Confirm trigger="取り込む" title="元のブランチへ取り込みます" confirmLabel="取り込む" testId="land"
        detail={`${item.changes} 件の変更が元のブランチへ入ります。${checks}。`}
        onConfirm={() => run(() => landTeam(team.id), "取り込みました")} />
    </div>
  );
}

function CloseButton({ team }: { team: Team }) {
  const run = useTeamAction();
  return (
    <Confirm trigger="閉じる" title="チームを完了にして閉じます" confirmLabel="閉じる" testId="close"
      detail="残った仕事は取り下げになります。取り込みはしません（取り込みは別に行います）。"
      onConfirm={() => run(() => closeTeam(team.id), "チームを閉じました")} />
  );
}

function StuckRow({ team, item }: { team: Team; item: Extract<RoomAttention, { kind: "stuck" }> }) {
  const run = useTeamAction();
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const wrap = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await run(fn, done); setAsking(false); } catch { /* run が知らせる */ } finally { setBusy(false); }
  };
  const teamLink = `/commander?view=team&team=${encodeURIComponent(team.id)}`;
  return (
    <div data-conversation-team-stuck={item.task} className="mt-2 rounded-xl bg-amber-50 p-2 text-xs dark:bg-amber-950/40">
      <p className="font-semibold text-amber-900 dark:text-amber-100">仕事 #{item.task} が止まっています</p>
      <p className="mt-0.5 break-words">{item.text}{item.reason === "no_handoff" ? "（引き継ぎ先がありません）" : ""}</p>
      {asking ? (
        <div className="mt-1.5 flex gap-1.5">
          <label htmlFor={`redo-${team.id}-${item.task}`} className="sr-only">やり直しの指示</label>
          <input id={`redo-${team.id}-${item.task}`} value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} autoFocus
            placeholder="直してほしい点（空なら「もう一度」）" className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs dark:border-zinc-600 dark:bg-zinc-950" />
          <button type="button" disabled={busy} className={primaryButtonClass}
            onClick={() => void wrap(() => redoTask(team.id, item.task, note.trim() || "もう一度やり直してください"), "やり直しを頼みました")}>頼む</button>
          <button type="button" className={secondaryButtonClass} onClick={() => setAsking(false)}>やめる</button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-x-3">
          {item.reason === "no_handoff"
            ? <Link to={teamLink} className={`${LINK} ${HIT}`}>担い手を選ぶ（Nexarch）</Link>
            : <button type="button" disabled={busy} className={`${LINK} ${HIT}`} data-team-redo onClick={() => setAsking(true)}>やり直す</button>}
          <Confirm trigger="外す" title={`仕事 #${item.task} を取り下げます`} confirmLabel="外す" danger testId={`drop-${item.task}`}
            detail="取り下げた仕事は段の数と警告から外れます。"
            onConfirm={() => run(() => dropTask(team.id, item.task, "会話から取り下げ"), "取り下げました")} />
        </div>
      )}
    </div>
  );
}

function DraftCard({ team, busy, act }: { team: Team; busy: boolean; act: (fn: () => Promise<unknown>, done: string) => Promise<void> }) {
  const original = team.room?.draft ?? "";
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(original);
  const edited = text.trim() !== original.trim();
  const closed = Boolean(team.room?.local_only);
  const machine = useMachineChoice(closed, team.room?.draft_machine);
  return (
    <div data-conversation-team-body>
      <p className="text-xs text-zinc-600 dark:text-zinc-300">
        この会話から AI アシスタントが書きました。読んで直してから任せてください。押すまでチームは動きません。
      </p>
      {team.room?.draft_error && (
        <p data-team-draft-error className="mt-2 whitespace-pre-wrap break-words rounded-lg bg-amber-50 p-2 text-xs text-amber-900 dark:bg-amber-950/40 dark:text-amber-100">始められませんでした: {team.room.draft_error}</p>
      )}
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
            : <p key={i} className="whitespace-pre-wrap">{line || " "}</p>)}
        </div>
      )}
      <div className="mt-2"><MachineSelect all={machine.all} value={machine.value} onChange={machine.choose} closed={closed} disabled={busy} /></div>
      <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
        <button type="button" disabled={busy} className="mr-auto min-h-11 text-xs font-semibold text-zinc-600 underline dark:text-zinc-300"
          onClick={() => setEditing((v) => !v)}>{editing ? "直し終える" : "直す"}</button>
        <button type="button" disabled={busy} className={secondaryButtonClass}
          onClick={() => void act(() => discardTeamDraft(team.id), "依頼をやめました")}>やめる</button>
        <button type="button" disabled={busy || !text.trim()} className={primaryButtonClass} data-team-draft-start
          onClick={() => void act(() => startTeamDraft(team.id, edited ? text : "", machine.value), "AI チームに任せました")}>この内容で任せる</button>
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

/** 走っているチームリーダーへの伝言。request: 終わったチームへの続きの依頼（同じ作業場所で、続きから始まる）。 */
function NoteInput({ team, request = false, onClose }: { team: Team; request?: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const title = request ? "直してほしいこと" : "チームリーダーに伝える";
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try {
      await (request ? askLeader(team.id, text.trim()) : noteLeader(team.id, text.trim()));
      show(request ? "チームに頼みました" : "チームリーダーへ伝えました");
      void qc.invalidateQueries({ queryKey: ["commander-teams"] });
      setText(""); onClose();
    }
    catch (e) { show(e instanceof Error ? e.message : "伝えられませんでした", "error"); } finally { setBusy(false); }
  };
  return (
    <div className="mt-1 flex w-full gap-1.5" data-conversation-team-note>
      <label htmlFor={`note-${team.id}`} className="sr-only">{title}</label>
      <input id={`note-${team.id}`} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} autoFocus
        placeholder="指示・直してほしい点" className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-xs dark:border-zinc-600 dark:bg-zinc-950"
        onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) void send(); }} />
      <button type="button" disabled={busy || !text.trim()} onClick={() => void send()} className={primaryButtonClass}>{request ? "頼む" : "伝える"}</button>
      <button type="button" onClick={onClose} className={secondaryButtonClass}>やめる</button>
    </div>
  );
}
