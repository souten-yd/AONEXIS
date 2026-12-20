/** AI チームの「いま」を 1 画面で見せる（リーダーと担い手のアバター・6 段の道・一文のまとめ）。
 *
 * 何をするチームか・誰がいて・どこまで進んだかを、文字の札を並べずに図で見せる。
 * 段（調査→計画→実装→評価→統合→試験）はタスクと計画の段から求め、丸いノードを 1 本の道でつなぐ
 * （終わった所までは緑、いまの段は青で脈打つ、まだは灰色）。進んでいる所だけ動かす（team-motion.css。端末が動きを減らす設定なら明滅だけ）。
 * 2026-11-29 利用者「グラフィカルでアトラクティブで楽しく。動きがもっとあるとよい」: 進み具合の輪（Linear）・計画の流れ図
 * （GitHub Actions のジョブのグラフ・LangGraph Studio の動いている線）・最近の出来事（Claude Code のチームの動いている感じ）・
 * 質問の札・完了の祝いを足した。
 * 担い手の状態は「色・形・動き・文字」で分ける（色だけに頼らない）。判定は `memberStatus()` の 1 か所。
 *   作業中 = 青・破線の輪がゆっくり回る / 待ち = 琥珀・砂時計・輪は動かない / 止まった = 赤・斜線と ×・実線の輪 / 済み = 緑・チェック。
 * 段やアバターを押すと、その中身（仕事・最後の行・CLI とモデル・使用量・報告）がその場で開く。
 * 細かい値（モデルなど）はエキスパートのときだけ添える。事実はチームの板（ControlDeck 側）が正本で、この部品は表示だけを行う。 */
import { useState } from "react";
import {
  memberKey, STATE_LABEL,
  type CommanderConsole,
  type Team,
  type TeamMember,
  type TeamTask,
} from "../../api/commander";
import {
  IconBranch, IconChat, IconCheck, IconChevronRight, IconClipboardList, IconFastForward, IconHammer, IconRestart, IconSearch, IconSend,
  IconSparkle, IconStop, IconTest, IconX,
} from "../../components/icons";
import { UsageLine } from "./UsageLine";
import { flowState, TeamPlanFlow } from "./TeamPlanFlow";
import "./team-motion.css";
import { prefersReducedMotion } from "../../lib/motion";
import { WORK_KINDS, workRole } from "../workflows/workKinds";

type StageId = "explore" | "plan" | "implement" | "review" | "integrate" | "verify";
type StageState = "done" | "active" | "attention" | "waiting";

const STAGES: ReadonlyArray<{ id: StageId; label: string; Icon: typeof IconSearch }> = [
  { id: "explore", label: "調査", Icon: IconSearch },
  { id: "plan", label: "計画", Icon: IconClipboardList },
  { id: "implement", label: "実装", Icon: IconHammer },
  { id: "review", label: "評価", Icon: IconChat },  // 「済み」のチェックと区別する（2026-11-28 Claude のデザインの見直し）
  { id: "integrate", label: "統合", Icon: IconBranch },
  { id: "verify", label: "試験", Icon: IconTest },
];

/** ノードの見た目。active は脈打つ輪を別に重ねる。 */
const NODE_STYLE: Record<StageState, string> = {
  done: "bg-emerald-500/15 text-emerald-700 dark:bg-emerald-400/15 dark:text-emerald-300",   // 済みは淡く（2026-12-04 利用者「緑がクドイ」）。緑の強い色は全体の完了の 1 か所だけ
  active: "bg-accent-600 text-white",
  attention: "bg-red-600 text-white",
  waiting: "border-2 border-zinc-300 bg-white text-zinc-400 dark:border-zinc-600 dark:bg-zinc-900 dark:text-zinc-500",
};
/** その段へ入ってくる線（前の段から）。 */
const LINE_STYLE: Record<StageState, string> = {
  done: "bg-zinc-300 dark:bg-zinc-700",
  active: "bg-gradient-to-r from-zinc-300 to-accent-500 dark:from-zinc-700 dark:to-accent-500",
  attention: "bg-gradient-to-r from-zinc-300 to-red-500 dark:from-zinc-700 dark:to-red-500",
  waiting: "bg-zinc-200 dark:bg-zinc-700",
};
const LABEL_STYLE: Record<StageState, string> = {
  done: "text-zinc-600 dark:text-zinc-300",
  active: "text-accent-700 dark:text-accent-300",
  attention: "text-red-700 dark:text-red-300",
  waiting: "text-zinc-500 dark:text-zinc-400",
};

/** 役割ごとのアバターの色。色は作業の種類の表（workKinds）の 1 か所から引く（AI アシスタントの子の札と同じ色）。 */
const LEADER_AVATAR = WORK_KINDS.lead.solid;

const isHeadless = (m: TeamMember | undefined) => m?.kind === "headless";

// ---- 担い手の状態（1 か所で決める） ----

export type MemberStatusKind = "working" | "waiting" | "stopped" | "done";
export interface MemberStatus {
  kind: MemberStatusKind;
  /** 小さな札の文字（作業中・待ち・止まった・済み）。 */
  tag: string;
  /** 詳細に出す説明（なぜそうなのか）。 */
  reason: string;
}

const STATUS_TAG: Record<MemberStatusKind, string> = { working: "作業中", waiting: "待ち", stopped: "止まった", done: "済み" };
const mk = (kind: MemberStatusKind, reason: string): MemberStatus => ({ kind, tag: STATUS_TAG[kind], reason });

/** 担い手の状態。仕事の status（doing/todo/blocked/done）・ヘッドレスの run の状態・コンソールの commander_state（STATE_LABEL）から作る。
 * 止まった＞作業中＞待ち＞済み の順に強い方を採る（止まりは見逃さない）。 */
export function memberStatus(team: Team, m: TeamMember, consoles: CommanderConsole[]): MemberStatus {
  const key = memberKey(m);
  const mine = team.tasks.filter((t) => t.assignee === key);
  const open = mine.filter((t) => t.status !== "done");
  const runDead = (t: TeamTask) => t.run != null && ["failed", "stopped", "interrupted"].includes(t.run.status);
  if (m.role === "leader" && team.leader_run) {
    const r = team.leader_run.status;
    if (r === "failed" || r === "stopped" || r === "blocked") return mk("stopped", "チームリーダーが止まりました");
  }
  if (isHeadless(m)) {
    if (open.some((t) => t.status === "blocked" || runDead(t))) return mk("stopped", "仕事が止まりました（失敗・中断）");
    if (open.some((t) => t.run?.status === "running" || t.status === "doing" && !t.limited_at && t.run?.status !== "limited")) return mk("working", "仕事を進めています");
    if (open.some((t) => t.limited_at || t.run?.status === "limited")) return mk("waiting", "上限が回復するのを待っています");
    if (open.length === 0 && mine.length > 0) return mk("done", "渡された仕事はすべて終わりました");
    return mk("waiting", "次の仕事を待っています");
  }
  const item = consoles.find((c) => c.id === m.session_id);
  if (!item) return mk("stopped", "コンソールが閉じています");
  const st = item.commander_state ?? (item.alive ? "waiting" : "exited");
  if (st === "error" || st === "exited") return mk("stopped", STATE_LABEL[st]);
  if (open.some((t) => t.status === "blocked")) return mk("stopped", "仕事が止まりました");
  if (st === "working") return mk("working", "仕事を進めています");
  if (st === "limited") return mk("waiting", STATE_LABEL.limited);
  if (open.length === 0 && mine.length > 0) return mk("done", "渡された仕事はすべて終わりました");
  return mk("waiting", STATE_LABEL.waiting);
}

/** リーダー自身の状態（走っている・質問を待つ・止まった・結果が出た）。 */
function leaderStatus(team: Team): MemberStatus {
  const r = team.leader_run?.status;
  if (r === "failed" || r === "stopped" || r === "blocked") return mk("stopped", "チームリーダーが止まりました");
  if (r === "running") return mk("working", "計画し、仕事を割り振っています");
  if ((team.questions ?? []).some((q) => q.answer === null)) return mk("waiting", "あなたの答えを待っています");
  if (team.result) return mk("done", "結果をまとめました");
  return mk("waiting", "次の依頼を待っています");
}

const RING_TONE: Record<MemberStatusKind, string> = {
  working: "border-2 border-dashed border-accent-500 nx-spin",
  waiting: "border-2 border-amber-400 dark:border-amber-500",
  stopped: "border-2 border-red-500",
  done: "border-2 border-zinc-300 dark:border-zinc-600",
};
const TAG_TONE: Record<MemberStatusKind, string> = {
  working: "bg-accent-50 text-accent-700 dark:bg-accent-950/50 dark:text-accent-300",
  waiting: "bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300",
  stopped: "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300",
  done: "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300",
};

function Hourglass({ className = "" }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round" strokeLinejoin="round" aria-hidden className={className}>
      <path d="M6 3h12M6 21h12M7 3c0 5 5 6 5 9s-5 4-5 9M17 3c0 5-5 6-5 9s5 4 5 9" />
    </svg>
  );
}

/** 丸いアバター。輪（形・動き）・右下の印・止まったときの斜線で状態を示す。 */
function Avatar({ initial, tone, status, size = "md" }: { initial: string; tone: string; status: MemberStatusKind; size?: "md" | "lg" }) {
  const dim = size === "lg" ? "h-14 w-14" : "h-11 w-11";
  return (
    <span aria-hidden data-avatar-ring={status} className={`relative flex ${dim} shrink-0 items-center justify-center ${status === "working" ? "nx-halo cd-calm" : ""}`}>
      <span className={`absolute inset-0 rounded-full ${RING_TONE[status]}`} />
      <span className={`relative flex h-[78%] w-[78%] items-center justify-center overflow-hidden rounded-full text-sm font-bold text-white ${tone} ${status === "stopped" ? "opacity-70 saturate-50" : ""}`}>
        {initial}
        {status === "stopped" && (
          <svg viewBox="0 0 24 24" className="absolute inset-0 h-full w-full text-red-100" aria-hidden><path d="M4 20 20 4" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" /></svg>
        )}
      </span>
      {status !== "working" && (
        <span className={`absolute -bottom-0.5 -right-0.5 flex h-[18px] w-[18px] items-center justify-center rounded-full border-2 border-white text-white dark:border-zinc-900 ${status === "done" ? "bg-emerald-500" : status === "stopped" ? "bg-red-600" : "bg-amber-500"}`}>
          {status === "done" ? <IconCheck className="h-2.5 w-2.5" /> : status === "stopped" ? <IconX className="h-2.5 w-2.5" /> : <Hourglass className="h-2.5 w-2.5" />}
        </span>
      )}
    </span>
  );
}

function StatusTag({ status, className = "" }: { status: MemberStatus; className?: string }) {
  return <span data-status-tag={status.kind} className={`whitespace-nowrap rounded-full px-1.5 py-px text-[10px] font-semibold ${TAG_TONE[status.kind]} ${className}`}>{status.tag}</span>;
}

/** 担い手のアバターの色: チームの役の名前（explore・実装・難所 など）があればそれ、無ければ担い手の役から種類を引く。 */
function roleTone(team: Team, m: TeamMember): string {
  const name = team.roles?.find((r) => r.id === m.role_id)?.name ?? "";
  return workRole(name || m.role).kind.solid;
}

/** 段ごとの数（計画の項目とタスクを合わせて数える。二重に数えない）。 */
function stageCounts(team: Team, tier: "explore" | "implement" | "review") {
  // 取り下げ（別の仕事でやり直した・不要になった）は数えない（2026-11-28 利用者「開発が終わっているのに 0 になっている」）
  const dropped = new Set(team.tasks.filter((t) => t.status === "dropped").map((t) => t.id));
  const items = (team.plan?.items ?? []).filter((i) => i.tier === tier && !i.removed && !(i.task_id != null && dropped.has(i.task_id)));
  const taskIds = new Set(items.map((i) => i.task_id).filter((id): id is number => id != null));
  const tasks = team.tasks.filter((t) => t.tier === tier && !taskIds.has(t.id) && t.status !== "dropped");
  const done = items.filter((i) => i.status === "done" || i.status === "integrated").length
    + tasks.filter((t) => t.status === "done").length;
  // 進んでいるか・止まっているかは、計画の項目に紐づくタスクも含めて見る（数からは除いても状態は拾う）。
  const tierTasks = team.tasks.filter((t) => t.tier === tier);
  const active = tierTasks.some((t) => t.status === "doing" || t.run?.status === "running")
    || items.some((i) => i.status === "delegated" && team.leader_run?.status === "running");
  const attention = team.tasks.some((t) => t.tier === tier && t.status !== "dropped" && (t.status === "blocked" || t.blocked_reason === "no_handoff"));
  return { total: items.length + tasks.length, done, active, attention };
}

function stageOf(team: Team): Array<{ id: StageId; label: string; state: StageState; total: number; done: number; Icon: typeof IconSearch }> {
  const items = (team.plan?.items ?? []).filter((i) => !i.removed);
  const leaderRunning = team.leader_run?.status === "running";
  const byTier = {
    explore: stageCounts(team, "explore"),
    implement: stageCounts(team, "implement"),
    review: stageCounts(team, "review"),
  };
  const result = team.result;
  const checks = result?.checks?.status;
  const integrateReady = Boolean(result && result.can_land && !result.landed);
  return STAGES.map(({ id, label, Icon }) => {
    let state: StageState = "waiting";
    let total = 0;
    let done = 0;
    if (id === "explore") {
      const s = byTier.explore;
      ({ total, done } = s);
      state = s.attention ? "attention" : s.active ? "active" : s.total > 0 && s.done >= s.total ? "done" : leaderRunning && items.length === 0 ? "active" : items.length > 0 ? "done" : "waiting";
    } else if (id === "plan") {
      total = items.length;
      done = team.plan ? total : 0;
      state = team.plan ? "done" : leaderRunning ? "active" : "waiting";
    } else if (id === "implement" || id === "review") {
      const s = byTier[id];
      ({ total, done } = s);
      state = s.attention ? "attention" : s.active ? "active" : s.total > 0 && s.done >= s.total ? "done" : "waiting";
    } else if (id === "integrate") {
      // 担い手の実装をチームのブランチへまとめた数（実装の「済み」は統合済み）。元のブランチへの取り込みは要約で言う。
      // 2026-11-28 利用者「統合は 0/1 だけど、なんで終わってるの？」: 取り込みのボタンを押したかだけを数えていた
      const s = byTier.implement;
      total = s.total;
      done = s.done;
      state = result?.outcome === "blocked" ? "attention" : total > 0 && done >= total ? "done" : done > 0 || integrateReady ? "active" : "waiting";
    } else {
      total = checks ? 1 : 0;
      done = checks === "passed" ? 1 : 0;
      state = checks === "passed" ? "done" : checks === "failed" || checks === "error" ? "attention" : "waiting";
    }
    return { id, label, state, total, done, Icon };
  });
}

/** 一文のまとめ（いま何が起きているか）。 */
export function missionSummary(team: Team): { text: string; attention: number } {
  const tasks = team.tasks;
  const attention = tasks.filter((t) => t.status !== "dropped" && (t.status === "blocked" || t.blocked_reason === "no_handoff")).length;
  const running = tasks.filter((t) => t.status === "doing" || t.run?.status === "running").length;
  const left = tasks.filter((t) => t.status === "todo" || t.status === "rejected").length;
  const stages = stageOf(team);
  const active = stages.find((s) => s.state === "active");
  const done = tasks.filter((t) => t.status === "done").length;
  if (team.leader_run?.status === "running") return { text: team.plan ? "チームリーダーが仕事を割り振っています" : "チームリーダーが調べて計画しています", attention };
  // チームリーダーが完了したら、残りの段の数に引っぱられず「完了」と言う（2026-11-28 利用者「開発が終わっているのに…」）
  // 担い手がまだ走っていれば完了とは言わない（finish の still_running）
  if ((team.leader_run?.status === "done" || team.leader_run?.finish?.outcome === "done") && running === 0) {
    return { text: team.result?.landed ? "完了しました（取り込み済み）" : "完了しました（取り込み待ち）", attention };
  }
  if (attention > 0) return { text: `${attention} 件が要対応です（止まった・引き継ぎ先なし）`, attention };
  if (active) return { text: `${active.label}を${running > 0 ? ` ${running} 人が` : ""}進めています${left > 0 ? `（残り ${left} 件）` : ""}`, attention };
  if (team.result) {
    return {
      text: team.result.landed ? "完了しました（ブランチを取り込み済み）" : team.result.outcome === "done" ? "完了しました（取り込み待ち）" : "止まっています。要対応を開いてください",
      attention,
    };
  }
  if (tasks.length === 0) return { text: "まだ仕事はありません。上の一文から頼むと始まります", attention };
  return { text: `完了 ${done}／${tasks.length} 件`, attention };
}


// ---- 見て楽しい表示の部品（2026-11-29 利用者「グラフィカルでアトラクティブで楽しく。動きがもっとあるとよい」）----

/** 全体の進み具合（計画の項目の済み／全体。計画が無ければ仕事の数）。 */
export function missionProgress(team: Team): { done: number; total: number } {
  const items = (team.plan?.items ?? []).filter((i) => !i.removed);
  if (items.length > 0) {
    const live = items.map((i) => flowState(i, i.task_id != null ? team.tasks.find((t) => t.id === i.task_id) : undefined)).filter((s) => s !== "dropped");
    return { done: live.filter((s) => s === "done").length, total: live.length };
  }
  const tasks = team.tasks.filter((t) => t.status !== "dropped");
  return { done: tasks.filter((t) => t.status === "done").length, total: tasks.length };
}

/** 進み具合の輪（Linear の進み具合の輪にならう）。値が変わるとなめらかに満ちる。 */
function ProgressRing({ done, total, finished }: { done: number; total: number; finished: boolean }) {
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;
  const r = 19, c = 2 * Math.PI * r;
  return (
    <span data-mission-progress={pct} role="img" aria-label={`進み具合 ${done}/${total}`} className="relative flex h-12 w-12 shrink-0 items-center justify-center">
      <svg viewBox="0 0 48 48" className="absolute inset-0 h-12 w-12 -rotate-90" aria-hidden>
        <circle cx="24" cy="24" r={r} fill="none" strokeWidth="5" className="stroke-zinc-200 dark:stroke-zinc-800" />
        <circle cx="24" cy="24" r={r} fill="none" strokeWidth="5" strokeLinecap="round" strokeDasharray={c}
          strokeDashoffset={c * (1 - pct / 100)} className={`nx-ring-fill ${finished || pct === 100 ? "stroke-emerald-500/50" : "stroke-accent-500"}`} />
      </svg>
      <span className="num relative text-[11px] font-bold leading-none">{finished && pct === 100 ? <IconCheck className="h-4 w-4 text-emerald-600 dark:text-emerald-400" /> : `${pct}%`}</span>
    </span>
  );
}

/** 時系列の出来事の種類ごとの印と色。 */
const FEED_META: Record<string, { Icon: typeof IconSearch; tone: string }> = {
  request: { Icon: IconSend, tone: "bg-zinc-500" },
  plan: { Icon: IconClipboardList, tone: "bg-accent-500" },
  decision: { Icon: IconClipboardList, tone: "bg-accent-500" },
  progress: { Icon: IconSparkle, tone: "bg-sky-500" },
  ask: { Icon: IconChat, tone: "bg-amber-500" },
  answer: { Icon: IconCheck, tone: "bg-amber-500" },
  integrate: { Icon: IconBranch, tone: "bg-violet-500" },
  land: { Icon: IconBranch, tone: "bg-zinc-500" },
  finish: { Icon: IconCheck, tone: "bg-emerald-500" },
  handoff: { Icon: IconFastForward, tone: "bg-orange-500" },
  resume: { Icon: IconRestart, tone: "bg-sky-500" },
  stop: { Icon: IconStop, tone: "bg-red-500" },
};
const FEED_KINDS = ["progress", "ask", "answer", "finish", "decision", "handoff", "resume", "stop", "integrate", "land"];

/** いま起きたこと（最新 3 件）。新しく入った行は下からふわっと出る（Claude Code のチームの「動いている感じ」にならう）。 */
function MissionFeed({ team }: { team: Team }) {
  const rows = (team.timeline ?? []).filter((r) => FEED_KINDS.includes(r.kind)).slice(-3).reverse();
  if (rows.length === 0) return null;
  return (
    <ol data-mission-feed aria-label="最近の出来事" className="mt-3 grid min-w-0 gap-1.5">
      {rows.map((r, i) => {
        const meta = FEED_META[r.kind] ?? FEED_META.progress;
        return (
          <li key={`${r.at}-${r.text}`} data-mission-feed-row={r.kind}
            className={`nx-enter cd-calm flex min-w-0 items-start gap-2 text-xs ${i === 0 ? "text-zinc-800 dark:text-zinc-100" : "text-zinc-500 dark:text-zinc-400"}`}>
            <span aria-hidden className={`mt-px flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-white ${meta.tone} ${i === 0 ? "" : "opacity-60"}`}><meta.Icon className="h-3 w-3" /></span>
            <span className="min-w-0 flex-1 break-words leading-5">{r.text}</span>
            <time className="num shrink-0 leading-5 text-[10px] text-zinc-400">{new Date(r.at * 1000).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" })}</time>
          </li>
        );
      })}
    </ol>
  );
}

const CONFETTI = ["bg-emerald-400", "bg-accent-500", "bg-amber-400", "bg-violet-500", "bg-rose-400", "bg-sky-400"];

/** 完了の祝い。弾ける紙ふぶきはこの端末で結果ごとに 1 回だけ（何度も開くたびに騒がない）。 */
function Celebrate({ team }: { team: Team }) {
  const result = team.result!;
  const key = `cd-nx-celebrated:${team.id}:${result.finished_at}`;
  const [burst] = useState(() => {
    try { if (sessionStorage.getItem(key)) return false; sessionStorage.setItem(key, "1"); } catch { /* 保存できなくても祝う */ }
    return true;
  });
  return (
    <div data-mission-celebrate={result.landed ? "landed" : "done"} role="status"
      className="nx-enter cd-calm relative mt-3 flex min-w-0 items-center gap-3 overflow-hidden rounded-2xl border border-zinc-200 bg-white px-3 py-2.5 dark:border-zinc-800 dark:bg-zinc-900">
      <span className="relative flex h-9 w-9 shrink-0 items-center justify-center">
        {burst && CONFETTI.concat(CONFETTI).map((tone, i) => {
          const a = (i / 12) * Math.PI * 2;
          return <span key={i} aria-hidden data-confetti className={`nx-confetti ${tone}`} style={{
            ["--dx" as string]: `${Math.round(Math.cos(a) * (26 + (i % 3) * 8))}px`, ["--dy" as string]: `${Math.round(Math.sin(a) * (22 + (i % 2) * 10))}px`,
            ["--rot" as string]: `${(i % 2 ? 1 : -1) * (90 + i * 20)}deg`, ["--delay" as string]: `${(i % 4) * 40}ms`, marginLeft: -3.5, marginTop: -3.5,
          }} />;
        })}
        <span className="nx-pop cd-calm relative flex h-9 w-9 items-center justify-center rounded-full bg-emerald-500 text-white"><IconCheck className="h-5 w-5" /></span>
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-bold text-zinc-900 dark:text-zinc-100">チームの仕事が完了しました</span>
        <span className="block text-xs text-zinc-500 dark:text-zinc-400">
          {result.landed ? "元のブランチへ取り込み済みです" : result.can_land ? "下の「取り込む」で元のブランチへ入れられます" : "結果を下にまとめました"}
        </span>
      </span>
    </div>
  );
}

/** 質問があるときの目立つ札（押すと質問の欄へ移る）。 */
function QuestionChip({ count }: { count: number }) {
  return (
    <button type="button" data-mission-question={count}
      onClick={() => document.querySelector("[data-team-attention]")?.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "center" })}
      className="nx-enter cd-calm mt-3 flex min-h-11 w-full min-w-0 items-center gap-2 rounded-2xl border border-amber-300 bg-amber-50 px-3 text-left text-sm font-semibold text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-100">
      <span aria-hidden className="nx-bob cd-calm flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-amber-500 text-xs font-black text-white">?</span>
      <span className="min-w-0 flex-1 break-words">チームリーダーが質問しています{count > 1 ? `（${count} 件）` : ""}</span>
      <span className="shrink-0 text-xs underline">答える</span>
    </button>
  );
}

/** チームの表示（リーダー・6 段の道・担い手のアバター・押すと開く中身）。 */
export function TeamMission({
  team, expert, consoles, consoleName, onOpenConsole,
}: {
  team: Team;
  expert: boolean;
  consoles: CommanderConsole[];
  consoleName: (sid: string) => string;
  onOpenConsole: (id: string) => void;
}) {
  const [openStage, setOpenStage] = useState<StageId | null>(null);
  const [openMember, setOpenMember] = useState<string | null>(null);
  const stages = stageOf(team);
  const summary = missionSummary(team);
  const leader = leaderStatus(team);
  const members = team.members.filter((m) => !m.auto);
  const stageTasks = openStage ? tasksOfStage(team, openStage) : [];
  const opened = members.find((m) => memberKey(m) === openMember);

  const nameOf = (m: TeamMember) => (isHeadless(m) ? `${m.label || m.cli || "ヘッドレス"}` : consoleName(memberKey(m)));
  const progress = missionProgress(team);
  const pendingQuestions = (team.questions ?? []).filter((q) => q.answer === null).length;
  const finished = team.result?.outcome === "done" && team.leader_run?.status !== "running";

  return (
    <section data-team-mission aria-label="チームの進み具合" className="mb-4 min-w-0 overflow-hidden rounded-3xl border border-zinc-200 bg-gradient-to-br from-white to-zinc-50 p-3 shadow-sm dark:border-zinc-800 dark:from-zinc-900 dark:to-zinc-950">
      <div data-mission-leader={leader.kind} className="flex min-w-0 items-center gap-3">
        <Avatar initial="★" tone={LEADER_AVATAR} status={leader.kind} size="lg" />
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs font-semibold text-zinc-500 dark:text-zinc-400">
            <span className="shrink-0 whitespace-nowrap">チームリーダー</span><StatusTag status={leader} className="shrink-0" />
            {team.leader_run?.model_label && (
              <span data-mission-leader-model className="min-w-0 max-w-full truncate rounded-full bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{team.leader_run.model_label}</span>
            )}
          </p>
          <p data-mission-summary data-mission-attention={summary.attention} className="mt-0.5 min-w-0 break-words text-sm font-semibold">{summary.text}</p>
        </div>
        {progress.total > 0 && <ProgressRing done={progress.done} total={progress.total} finished={finished} />}
      </div>
      {pendingQuestions > 0 && <QuestionChip count={pendingQuestions} />}
      {finished && <Celebrate team={team} />}

      <div data-mission-stages className="mt-4 flex min-w-0">
        {stages.map(({ id, label, state, total, done, Icon }, i) => {
          const open = openStage === id;
          return (
            <button
              key={id}
              type="button"
              data-mission-stage={id}
              data-mission-state={state}
              aria-expanded={open}
              aria-label={`${label}${total > 0 ? ` ${done}/${total}` : ""}`}
              onClick={() => setOpenStage(open ? null : id)}
              className="relative flex min-h-14 min-w-0 flex-1 flex-col items-center gap-1 rounded-xl px-0 pb-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
            >
              {i > 0 && <span aria-hidden data-mission-line={state} className={`absolute right-1/2 top-[15px] h-1 w-full rounded-full ${LINE_STYLE[state]} ${state === "active" ? "nx-sweep" : ""}`} />}
              <span aria-hidden className={`relative z-10 flex h-8 w-8 items-center justify-center rounded-full ${NODE_STYLE[state]} ${open ? "ring-2 ring-accent-400 ring-offset-2 ring-offset-white dark:ring-offset-zinc-900" : ""}`}>
                {state === "active" && <span data-mission-ping className="nx-ping cd-calm absolute inset-0 rounded-full bg-accent-400/60" />}
                {state === "done" ? <IconCheck className="relative h-4 w-4" /> : state === "attention" ? <IconX className="relative h-4 w-4" /> : <Icon className="relative h-4 w-4" />}
              </span>
              <span className={`whitespace-nowrap text-[11px] font-semibold leading-none ${LABEL_STYLE[state]}`}>{label}</span>
              <span className="num min-h-[10px] text-[10px] leading-none text-zinc-400 dark:text-zinc-500">{total > 0 ? `${done}/${total}` : ""}</span>
            </button>
          );
        })}
      </div>

      {openStage && (
        <div data-mission-stage-tasks={openStage} className="nx-enter cd-calm mt-2 rounded-2xl border border-zinc-200 bg-white p-2 text-xs dark:border-zinc-700 dark:bg-zinc-900">
          {stageTasks.length === 0 ? (
            <p className="px-1 py-1.5 text-zinc-500">この段の仕事はまだありません。</p>
          ) : (
            <ul className="grid gap-1">
              {stageTasks.map((t) => (
                <li key={t.id} className="flex min-w-0 items-start gap-2 rounded-xl px-1 py-1">
                  <span className={`mt-1 h-1.5 w-1.5 shrink-0 rounded-full ${t.status === "done" ? "bg-emerald-500" : t.status === "blocked" ? "bg-red-500" : t.status === "doing" ? "nx-breathe cd-calm bg-blue-500" : "bg-zinc-300"}`} />
                  <span className="min-w-0 flex-1 break-words">
                    <span className="num mr-1 text-zinc-400">#{t.id}</span>{t.title}
                    {t.assignee && <span className="ml-1 text-zinc-500">— {consoleName(t.assignee)}</span>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <TeamPlanFlow team={team} consoleName={consoleName} />

      {members.length > 0 && (
        <div data-mission-members className="mt-3 grid min-w-0 grid-cols-4 gap-1 pb-1 sm:flex sm:flex-wrap">
          {members.map((m) => {
            const key = memberKey(m);
            const title = nameOf(m);
            const st = memberStatus(team, m, consoles);
            const open = openMember === key;
            return (
              <button
                key={key}
                type="button"
                data-mission-member={key}
                data-mission-status={st.kind}
                aria-expanded={open}
                onClick={() => setOpenMember(open ? null : key)}
                className={`flex min-h-11 w-[5.5rem] shrink-0 flex-col items-center gap-1 rounded-2xl px-1 py-1.5 text-center hover:bg-zinc-100 dark:hover:bg-zinc-800 ${open ? "bg-zinc-100 dark:bg-zinc-800" : ""}`}
              >
                <Avatar initial={title.slice(0, 1)} tone={roleTone(team, m)} status={st.kind} />
                <span className="block w-full truncate text-xs font-semibold">{title}</span>
                <StatusTag status={st} />
                {/* どのモデルが担当しているか（利用者 2026-11-28）。普段から出す */}
                {m.model_label && <span data-mission-member-model className="block w-full truncate text-[10px] text-zinc-500 dark:text-zinc-400" title={m.model || m.model_label}>{m.model_label}</span>}
                {expert && m.model && m.model !== m.model_label && <span className="block w-full truncate font-mono text-[9px] text-zinc-400">{m.model}</span>}
                {st.kind === "working" && <span aria-hidden data-mission-member-busy className="nx-shimmer cd-calm mt-0.5 block h-1 w-10 rounded-full bg-accent-100 dark:bg-accent-900/50" />}
              </button>
            );
          })}
        </div>
      )}

      {opened && <MemberDetails team={team} m={opened} title={nameOf(opened)} consoles={consoles} onOpenConsole={onOpenConsole} />}
      <MissionFeed team={team} />
    </section>
  );
}

/** アバターを押すと開く詳細（今の仕事・最後の行・CLI とモデル・使用量・報告）。 */
function MemberDetails({ team, m, title, consoles, onOpenConsole }: {
  team: Team; m: TeamMember; title: string; consoles: CommanderConsole[]; onOpenConsole: (id: string) => void;
}) {
  const key = memberKey(m);
  const st = memberStatus(team, m, consoles);
  const mine = team.tasks.filter((t) => t.assignee === key && t.status !== "done");
  const running = mine.find((t) => t.run?.status === "running") ?? mine.find((t) => t.run);
  const lastDone = [...team.tasks].reverse().find((t) => t.assignee === key && t.status === "done" && t.report);
  const item = consoles.find((c) => c.id === m.session_id);
  const usage = running?.run?.usage;
  return (
    <div data-mission-member-details={key} className="nx-enter cd-calm mt-2 min-w-0 rounded-2xl border border-zinc-200 bg-white p-3 text-xs dark:border-zinc-700 dark:bg-zinc-900">
      <p className="flex flex-wrap items-center gap-1.5 text-sm font-semibold">
        <span className="min-w-0 break-words">{title}</span>
        <StatusTag status={st} />
      </p>
      <p data-mission-member-state={st.kind} className="mt-0.5 text-zinc-500 dark:text-zinc-400">{st.tag}・{st.reason}</p>
      <p data-mission-member-cli className="mt-1 break-all font-mono text-[11px] text-zinc-500 dark:text-zinc-400">
        {m.kind === "headless" ? "画面なし" : "コンソール"}{m.cli ? `・${m.cli}` : ""}{m.account ? `・${m.account}` : ""}{m.model ? `・${m.model}` : ""}{m.effort ? `・${m.effort}` : ""}
      </p>
      {mine.length > 0 ? (
        <ul className="mt-2 grid gap-0.5">
          {mine.slice(0, 4).map((t) => <li key={t.id} className="break-words">・{t.title}</li>)}
        </ul>
      ) : <p className="mt-2 text-zinc-500">いま持っている仕事はありません。</p>}
      {running?.run?.last_line && (
        <p data-mission-member-last className="mt-2 break-all rounded-lg bg-zinc-50 px-2 py-1 font-mono text-[11px] text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{running.run.last_line}</p>
      )}
      {usage && (
        <p data-mission-member-usage className="num mt-1 text-[11px] text-zinc-500">
          {usage.input_tokens.toLocaleString()} 入力・{usage.output_tokens.toLocaleString()} 出力{usage.cost_usd > 0 ? `・$${usage.cost_usd.toFixed(2)}` : ""}
        </p>
      )}
      {item && <UsageLine usage={item.commander_usage} className="mt-1" />}
      {lastDone?.report && (
        <p data-mission-member-report className="mt-2 break-words text-zinc-600 dark:text-zinc-300"><span className="font-semibold">報告</span>　{lastDone.report.summary}</p>
      )}
      {!isHeadless(m) && (
        <button type="button" onClick={() => onOpenConsole(key)} className="mt-2 flex min-h-8 items-center gap-0.5 font-semibold text-accent-600 underline dark:text-accent-400">
          コンソールを開く<IconChevronRight className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

/** 選んだ段の仕事（計画の項目と、段の付いたタスク）。 */
function tasksOfStage(team: Team, stage: StageId): TeamTask[] {
  if (stage === "integrate" || stage === "verify") return [];
  if (stage === "plan") {
    return (team.plan?.items ?? []).filter((i) => !i.removed).map((i) => team.tasks.find((t) => t.id === i.task_id)).filter((t): t is TeamTask => Boolean(t));
  }
  return team.tasks.filter((t) => t.tier === stage);
}
