/** Nexarch の管制室（案 E の段 1）: 全チームを「要対応・進行中・終わった」の 3 群で並べ、要対応はその場で片付ける。
 *
 * 2026-12-04 利用者「機能が増えてきて、意味が分からなくなった。管制室みたいな物を作って管理するとか」。それまでは
 * チームを 1 個の select で選ぶだけで、どのチームが質問で待っているか・止まっているかは 1 つずつ開かないと分からなかった。
 * - 一覧は要約の API（`?summary=true` の room）だけで描く（全文は取り直さない）。
 * - 要対応の行で、答える・再開する・引き継ぎ先を選ぶ・取り込む（確認つき）ができる。
 * - 行を押すとチームの詳細（今の画面）。1280px 以上は右に並べ、狭い画面は 1 画面にして ← で戻る。
 * - 計器の 1 行: 上限までの残り（アカウント）を主に、金額が分かる物（RunPod・OpenRouter）は金額も。
 * 元の画面へは Nexarch の「…」→「元の画面に戻す」（roomFlag.ts）。 */
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  answerLeaderQuestion, createAutoTeam, deleteTeam, fetchAccounts, fetchTeamsSummary, clearedText, landTeam, resumeLeader,
  type CommanderAccount, type CommanderConsole, type RoomAttention, type Team, type TeamRoom,
} from "../../api/commander";
import { fetchRunpodOverview, runpodOverviewKey } from "../../api/runpod";
import { selectCloud, useHomeSummary } from "../../api/homeSummary";
import { ConfirmDialog, EmptyState, primaryButtonClass, secondaryButtonClass, Skeleton } from "../../components/ui";
import { IconChevronRight } from "../../components/icons";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { useToasts } from "../../stores";
import { MaterialAttach } from "./TeamMaterials";
import { AutoTeamSheet, useExpert } from "./TeamRoles";
import { MachineSelect, remoteLine, useMachineChoice } from "./TeamMachine";
import { TeamView } from "./TeamView";
import "./team-motion.css";

const inputClass = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const GROUP_TITLE = "mb-1.5 flex items-baseline gap-2 px-1 text-xs font-semibold text-zinc-600 dark:text-zinc-300";
const PHASE_LABEL: Record<TeamRoom["phase"], string> = { "": "", plan: "計画", explore: "調査", implement: "実装", review: "評価" };
const EMPTY_ROOM: TeamRoom = {
  state: "idle", attention: [], phase: "", progress: { done: 0, total: 0 }, active: 0, leader_status: "", outcome: "", landed: false,
  request: "", started_at: 0, finished_at: 0, tokens: 0, cost_usd: 0,
  conversation_id: "", last: "", summary: "", can_land: false, draft: "",
};
const roomOf = (team: Team): TeamRoom => team.room ?? EMPTY_ROOM;

/** 経過（分・時間・日）。1 分未満は出さない。 */
function elapsedText(from: number, now = Date.now() / 1000): string {
  if (!from) return "";
  const min = Math.floor((now - from) / 60);
  if (min < 1) return "";
  if (min < 60) return `${min} 分`;
  if (min < 60 * 24) return `${Math.floor(min / 60)} 時間`;
  return `${Math.floor(min / (60 * 24))} 日`;
}
const usd = (value: number) => `$${value.toFixed(2)}`;

/** 終わったチームの一言。 */
function doneText(room: TeamRoom): string {
  if (room.landed) return "取り込み済み";
  if (room.leader_status === "stopped") return "止めた";
  if (room.outcome && room.outcome !== "done") return "止まった";
  return "完了";
}

// ---------------------------------------------------------------- 頼む欄

/** 一文で頼む（新しいチームができる）。資料を添える・作業場所を選ぶもここ。 */
function RoomAsk({ onAsked }: { onAsked: (id: string) => void }) {
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const [text, setText] = useState("");
  const [paths, setPaths] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [workdirSheet, setWorkdirSheet] = useState(false);
  const machine = useMachineChoice(false);
  const submit = async () => {
    setBusy(true);
    try {
      const made = await createAutoTeam(text.trim(), "", "", paths, machine.value);
      setText("");
      setPaths([]);
      onAsked(made.id);
      show("チームリーダーに頼みました");
    } catch (e) {
      show(e instanceof Error ? e.message : "頼めませんでした", "error");
    }
    setBusy(false);
  };
  return (
    <form data-room-ask className="mb-3 min-w-0" onSubmit={(e) => { e.preventDefault(); if (text.trim() && !busy) void submit(); }}>
      <div className="flex min-w-0 gap-2">
        <input
          aria-label="チームリーダーに頼む" value={text} maxLength={20000} placeholder="チームリーダーに頼む（一文で）"
          onChange={(e) => setText(e.target.value)} className={`${inputClass} min-w-0 flex-1`}
        />
        <button type="submit" data-room-ask-submit disabled={!text.trim() || busy} className={`${primaryButtonClass} shrink-0`}>頼む</button>
      </div>
      <div className="flex min-w-0 flex-wrap items-start gap-x-4">
        <div className="min-w-0 flex-1"><MaterialAttach paths={paths} onChange={setPaths} /></div>
        <button type="button" data-room-workdir onClick={() => setWorkdirSheet(true)}
          className="mt-1.5 flex min-h-8 shrink-0 items-center text-xs font-semibold text-accent-700 underline dark:text-accent-300">
          作業場所を選んで頼む
        </button>
      </div>
      <MachineSelect all={machine.all} value={machine.value} onChange={machine.choose} disabled={busy} />
      {workdirSheet && (
        <AutoTeamSheet expert={expert} pickWorkdir initialGoal={text} onClose={() => setWorkdirSheet(false)}
          onCreated={(id) => { setText(""); setPaths([]); onAsked(id); }} />
      )}
    </form>
  );
}

// ---------------------------------------------------------------- 計器

/** そのアカウントで一番きつい枠の残り（%）。使用率が無ければ null。 */
function remainOf(a: CommanderAccount): { five: number | null; week: number | null } {
  const left = (w: { used_percent: number } | null | undefined) => (w ? Math.max(0, Math.round(100 - w.used_percent)) : null);
  return { five: left(a.usage?.five_hour), week: left(a.usage?.seven_day) };
}

function LimitChip({ cli, name }: { cli: string; name: string }) {
  const { data } = useQuery({ queryKey: ["commander-accounts", cli], queryFn: () => fetchAccounts(cli), staleTime: 60_000, refetchInterval: 60_000 });
  // 同じログインの写しは先頭だけ。CLI ごとに、残りが一番少ないアカウントを出す（次に止まるのはそこ）
  const rows = (data ?? []).filter((a) => !a.same_login_as).map(remainOf).filter((r) => r.five != null || r.week != null);
  if (rows.length === 0) return null;
  const worst = rows.reduce((a, b) => (Math.min(a.five ?? 100, a.week ?? 100) <= Math.min(b.five ?? 100, b.week ?? 100) ? a : b));
  const low = Math.min(worst.five ?? 100, worst.week ?? 100) <= 20;
  return (
    <span data-room-limit={cli} data-room-limit-low={low ? "1" : "0"} className={`whitespace-nowrap ${low ? "font-semibold text-amber-700 dark:text-amber-400" : ""}`}>
      {name}{worst.five != null && <> 5時間 <span className="num">{worst.five}%</span></>}
      {worst.five != null && worst.week != null && "・"}
      {worst.week != null && <>週 <span className="num">{worst.week}%</span></>}
    </span>
  );
}

/** 1 行の計器。主は「上限までの残り」（定額のログインは金額が出ない）。金額が分かる RunPod・OpenRouter は金額も出す。 */
function RoomGauges({ teams, onOpenAccounts }: { teams: Team[]; onOpenAccounts: () => void }) {
  const runpod = useQuery({ queryKey: runpodOverviewKey, queryFn: fetchRunpodOverview, staleTime: 60_000, retry: false });
  const cloud = useHomeSummary(selectCloud);
  const account = cloud.data?.account;
  const openrouter = account && account.supported ? account : null;
  const rp = runpod.data?.configured ? runpod.data : null;
  const teamCost = teams.reduce((sum, t) => sum + roomOf(t).cost_usd, 0);
  return (
    <div data-room-gauges className="mb-3 flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 rounded-xl bg-zinc-50 px-3 py-2 text-xs text-zinc-600 dark:bg-zinc-900/60 dark:text-zinc-300">
      <button type="button" data-room-limits onClick={onOpenAccounts} title="アカウントごとの内訳を開く"
        className="flex min-h-8 min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-left hover:text-zinc-900 dark:hover:text-white">
        <span className="font-semibold" title="アカウントの上限までの残り（5 時間の枠・週の枠）">残り</span>
        <LimitChip cli="claude" name="Claude" />
        <LimitChip cli="codex" name="Codex" />
        <span className="text-accent-700 underline dark:text-accent-300">内訳</span>
      </button>
      {(rp || openrouter || teamCost > 0) && (
        <span data-room-money className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
          <span className="font-semibold">金額</span>
          {rp && (
            <span data-room-money-runpod className="whitespace-nowrap">
              RunPod 今日 <span className="num">{usd(rp.spend_today)}</span>
              {rp.balance_usd != null && <>（残高 <span className="num">{usd(rp.balance_usd)}</span>）</>}
            </span>
          )}
          {openrouter && (
            <span data-room-money-openrouter className="whitespace-nowrap">
              OpenRouter{openrouter.usage_daily != null && <> 今日 <span className="num">{usd(openrouter.usage_daily)}</span></>}
              {(openrouter.limit_remaining ?? openrouter.balance) != null && <>（残り <span className="num">{usd((openrouter.limit_remaining ?? openrouter.balance)!)}</span>）</>}
            </span>
          )}
          {teamCost > 0 && <span data-room-money-teams className="whitespace-nowrap">チームの合計 <span className="num">{usd(teamCost)}</span></span>}
        </span>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 要対応の行

function AttentionAction({ team, item, onChanged, onOpen, onHandoff }: {
  team: Team; item: RoomAttention; onChanged: () => void; onOpen: () => void; onHandoff: (teamId: string, taskId: number) => void;
}) {
  const show = useToasts((s) => s.show);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmLand, setConfirmLand] = useState(false);
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await fn(); onChanged(); show(done); } catch (e) { show(e instanceof Error ? e.message : "操作できませんでした", "error"); }
    setBusy(false);
  };
  if (item.kind === "question") {
    const send = (value: string) => act(async () => { await answerLeaderQuestion(team.id, item.id, value); setAnswer(""); }, "答えました");
    return (
      <div data-room-attention="question" className="mt-2">
        <p className="whitespace-pre-wrap break-words text-sm">{item.text}</p>
        {item.options.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2">
            {item.options.map((o) => <button key={o} type="button" disabled={busy} onClick={() => void send(o)} className={secondaryButtonClass}>{o}</button>)}
          </div>
        )}
        <form className="mt-2 flex min-w-0 gap-2" onSubmit={(e) => { e.preventDefault(); if (answer.trim() && !busy) void send(answer.trim()); }}>
          <input aria-label={`${team.name}の質問への答え`} value={answer} maxLength={2000} placeholder={item.options.length ? "自由に書く" : "答えを書く"}
            onChange={(e) => setAnswer(e.target.value)} className={`${inputClass} min-w-0 flex-1`} />
          <button type="submit" disabled={!answer.trim() || busy} className={`${primaryButtonClass} shrink-0`}>答える</button>
        </form>
      </div>
    );
  }
  if (item.kind === "stopped") {
    return (
      <div data-room-attention="stopped" className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 break-words text-sm">
          チームリーダーが{item.status === "blocked" ? "完成できないと報告しました" : "止まりました"}{item.text ? `（${item.text}）` : ""}
        </p>
        <button type="button" data-room-resume disabled={busy} onClick={() => void act(() => resumeLeader(team.id), "再開しました")} className={`${primaryButtonClass} shrink-0`}>再開</button>
      </div>
    );
  }
  if (item.kind === "stuck") {
    return (
      <div data-room-attention="stuck" className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 break-words text-sm">
          仕事「{item.text}」が止まっています（{item.reason === "no_handoff" ? "上限で止まり、引き継ぎ先がありません" : "確認が通らず、自動で直せませんでした"}）
        </p>
        {item.reason === "no_handoff"
          ? <button type="button" data-room-handoff onClick={() => onHandoff(team.id, item.task)} className={`${primaryButtonClass} shrink-0`}>引き継ぎ先を選ぶ</button>
          : <button type="button" onClick={onOpen} className={`${secondaryButtonClass} shrink-0`}>開く</button>}
      </div>
    );
  }
  if (item.kind === "draft") {
    return (
      <div data-room-attention="draft" className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 text-sm">依頼書の下書きが、確認を待っています。</p>
        {item.conversation_id && <Link to={`/assistant?conversation=${encodeURIComponent(item.conversation_id)}`} className={`${secondaryButtonClass} shrink-0`}>会話を開く</Link>}
      </div>
    );
  }
  const checks = item.checks ? ({ passed: "合格", failed: "不合格", error: "実行できず" } as Record<string, string>)[item.checks] ?? item.checks : "確認なし";
  return (
    <div data-room-attention="land" className="mt-2">
      {item.text && <p className="line-clamp-2 break-words text-sm">{item.text}</p>}
      <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
        <p className="min-w-0 flex-1 text-xs text-zinc-600 dark:text-zinc-300">
          確認 <span className={item.checks === "failed" ? "font-semibold text-red-600 dark:text-red-400" : "font-semibold"}>{checks}</span>
          ・変更 <span className="num">{item.changes}</span> 件
        </p>
        <button type="button" onClick={onOpen} className={`${secondaryButtonClass} shrink-0`}>見る</button>
        <button type="button" data-room-land disabled={busy} onClick={() => setConfirmLand(true)} className={`${primaryButtonClass} shrink-0`}>取り込む</button>
      </div>
      {confirmLand && (
        <ConfirmDialog
          title={`「${team.name}」の変更を取り込みますか？`}
          message={`チームのブランチを元のブランチへ merge します（変更 ${item.changes} 件・確認 ${checks}）。作業場所に未コミットの変更があると断ります。`}
          confirmLabel="取り込む" danger={false} busy={busy}
          onConfirm={() => { setConfirmLand(false); void act(() => landTeam(team.id), "元のブランチへ取り込みました"); }}
          onClose={() => setConfirmLand(false)}
        />
      )}
    </div>
  );
}

const ATTENTION_TAG: Record<RoomAttention["kind"], { text: string; tone: string }> = {
  question: { text: "質問", tone: "bg-amber-100 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200" },
  stopped: { text: "停止", tone: "bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-300" },
  stuck: { text: "停止", tone: "bg-red-100 text-red-800 dark:bg-red-950/60 dark:text-red-300" },
  land: { text: "完了", tone: "bg-accent-100 text-accent-800 dark:bg-accent-900/40 dark:text-accent-200" },
  draft: { text: "下書き", tone: "bg-zinc-200 text-zinc-700 dark:bg-zinc-700 dark:text-zinc-200" },
};

function AttentionCard({ team, selected, onOpen, onChanged, onHandoff }: {
  team: Team; selected: boolean; onOpen: () => void; onChanged: () => void; onHandoff: (teamId: string, taskId: number) => void;
}) {
  const room = roomOf(team);
  const first = room.attention[0];
  return (
    <li data-room-row={team.id} data-room-state="attention" data-room-selected={selected ? "1" : "0"}
      className={`min-w-0 rounded-2xl border bg-white p-3 dark:bg-zinc-900 ${selected ? "border-accent-500 ring-1 ring-accent-500" : first?.kind === "question" ? "border-amber-300 dark:border-amber-700" : "border-zinc-200 dark:border-zinc-800"}`}>
      <button type="button" data-room-open={team.id} onClick={onOpen} aria-label={`${team.name}を開く`} className="flex min-h-11 w-full min-w-0 items-center gap-2 text-left">
        {first && <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${ATTENTION_TAG[first.kind].tone}`}>{ATTENTION_TAG[first.kind].text}</span>}
        <strong className="min-w-0 flex-1 truncate text-sm">{team.name}</strong>
        {room.attention.length > 1 && <span className="num shrink-0 text-xs text-zinc-500">ほか {room.attention.length - 1} 件</span>}
        <IconChevronRight className="shrink-0 text-zinc-400" />
      </button>
      {/* 行に出すのは一番重い 1 件。残りは開いて片付ける（詰め込みすぎない） */}
      {first && <AttentionAction team={team} item={first} onChanged={onChanged} onOpen={onOpen} onHandoff={onHandoff} />}
      {first && first.kind !== "question" && <div className="flex justify-end"><TidyTeam team={team} onChanged={onChanged} /></div>}
    </li>
  );
}

/** 要対応のまま要らなくなったチームを、その場で片付ける（2026-12-05 利用者「残件を消したいが消し方が分からなかった」。
 *  前は チームを開く → 設定 → いちばん下 の 1 か所だけだった）。消すのはチームの記録と作業場・チームのブランチ（設定の削除と同じ）。 */
function TidyTeam({ team, onChanged }: { team: Team; onChanged: () => void }) {
  const show = useToasts((s) => s.show);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try { const cleared = await deleteTeam(team.id); setConfirm(false); onChanged(); show(clearedText("チームを片付けました", cleared)); }
    catch (e) { show(e instanceof Error ? e.message : "片付けられませんでした", "error"); }
    setBusy(false);
  };
  return (
    <>
      <button type="button" data-room-tidy={team.id} onClick={() => setConfirm(true)}
        className="mt-2 min-h-11 rounded-lg px-2 text-xs text-zinc-500 hover:bg-zinc-100 hover:text-red-600 dark:hover:bg-zinc-800">
        要らなければ片付ける
      </button>
      {confirm && (
        <ConfirmDialog
          title={`「${team.name}」を片付けますか？`}
          message="チームと仕事の記録を消し、チームの作業場とブランチも片付けます。取り込んでいない変更は失われます。取り消せません。"
          confirmLabel="片付ける" danger busy={busy}
          onConfirm={() => void run()} onClose={() => setConfirm(false)}
        />
      )}
    </>
  );
}

// ---------------------------------------------------------------- 進行中・終わったの行

function RunningRow({ team, selected, onOpen, expert }: { team: Team; selected: boolean; onOpen: () => void; expert: boolean }) {
  const room = roomOf(team);
  const { done, total } = room.progress;
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;
  const idle = room.state === "idle";
  const elapsed = elapsedText(room.started_at);
  return (
    <li data-room-row={team.id} data-room-state={room.state} data-room-selected={selected ? "1" : "0"} className="min-w-0">
      <button type="button" data-room-open={team.id} onClick={onOpen} aria-label={`${team.name}を開く`}
        className={`block min-h-11 w-full min-w-0 rounded-2xl border bg-white p-3 text-left hover:border-zinc-300 dark:bg-zinc-900 dark:hover:border-zinc-700 ${selected ? "border-accent-500 ring-1 ring-accent-500" : "border-zinc-200 dark:border-zinc-800"}`}>
        <span className="flex min-w-0 items-center gap-2">
          <span aria-hidden className={`h-2.5 w-2.5 shrink-0 rounded-full ${idle ? "bg-zinc-300 dark:bg-zinc-600" : "nx-breathe cd-calm bg-accent-500"}`} />
          <strong className="min-w-0 flex-1 truncate text-sm">{team.name}</strong>
          <span data-room-phase className="shrink-0 text-xs font-semibold text-zinc-600 dark:text-zinc-300">
            {idle ? "待機中" : PHASE_LABEL[room.phase] || "進行中"}{total > 0 && <span className="num ml-1.5 font-normal text-zinc-500">{done}/{total}</span>}
          </span>
          <IconChevronRight className="shrink-0 text-zinc-400" />
        </span>
        {total > 0 && (
          <span aria-hidden className="mt-2 block h-1 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
            <span data-room-bar className="block h-full rounded-full bg-accent-500 transition-all" style={{ width: `${pct}%` }} />
          </span>
        )}
        {team.remote && <span data-room-remote className="mt-1.5 block truncate text-[11px] text-zinc-500 dark:text-zinc-400">{remoteLine(team)}</span>}
        {!idle && (room.active > 0 || elapsed || room.cost_usd > 0 || (expert && room.tokens > 0)) && (
          <span className="mt-1.5 flex min-w-0 flex-wrap gap-x-3 text-[11px] text-zinc-500 dark:text-zinc-400">
            {room.active > 0 && <span><span className="num">{room.active}</span> 人が作業中</span>}
            {elapsed && <span className="num">{elapsed}</span>}
            {room.cost_usd > 0 && <span className="num">{usd(room.cost_usd)}</span>}
            {expert && room.tokens > 0 && <span className="num">{room.tokens.toLocaleString()} トークン</span>}
          </span>
        )}
      </button>
    </li>
  );
}

function DoneRow({ team, selected, onOpen }: { team: Team; selected: boolean; onOpen: () => void }) {
  const room = roomOf(team);
  const at = room.finished_at || team.created_at;
  return (
    <li data-room-row={team.id} data-room-state="done" data-room-selected={selected ? "1" : "0"} className="min-w-0">
      <button type="button" data-room-open={team.id} onClick={onOpen} aria-label={`${team.name}を開く`}
        className={`flex min-h-11 w-full min-w-0 items-center gap-2 rounded-xl px-3 text-left hover:bg-zinc-50 dark:hover:bg-zinc-800/60 ${selected ? "bg-accent-50 dark:bg-accent-950/40" : ""}`}>
        <span className="min-w-0 flex-1 truncate text-sm text-zinc-700 dark:text-zinc-200">{team.name}</span>
        <span className="shrink-0 text-xs text-zinc-500">{doneText(room)}</span>
        {at > 0 && <time className="num shrink-0 text-xs text-zinc-400">{new Date(at * 1000).toLocaleDateString("ja-JP", { month: "numeric", day: "numeric" })}</time>}
        <IconChevronRight className="shrink-0 text-zinc-400" />
      </button>
    </li>
  );
}

// ---------------------------------------------------------------- 管制室

/** 要対応 → 進行中（動いている → 待機中）→ 終わった（新しい順）。 */
export function groupTeams(teams: Team[]): { attention: Team[]; running: Team[]; done: Team[] } {
  const by = (state: TeamRoom["state"]) => teams.filter((t) => roomOf(t).state === state);
  return {
    attention: by("attention"),
    running: [...by("running"), ...by("idle")],
    done: by("done").sort((a, b) => (roomOf(b).finished_at || b.created_at) - (roomOf(a).finished_at || a.created_at)),
  };
}

export function ControlRoom({
  consoles, cliName, onOpenConsole, onHandoff, onOpenAccounts,
}: {
  consoles: CommanderConsole[];
  cliName: (cliId: string) => string;
  onOpenConsole: (id: string) => void;
  onHandoff: (teamId: string, taskId: number) => void;
  onOpenAccounts: () => void;
}) {
  const qc = useQueryClient();
  const expert = useExpert();
  const wide = useMediaQuery("(min-width: 1280px)");
  const [searchParams, setSearchParams] = useSearchParams();
  const { data, isLoading } = useQuery({
    queryKey: ["commander-teams", "summary"], queryFn: fetchTeamsSummary, refetchInterval: 10_000, refetchIntervalInBackground: false,
  });
  const teams = data ?? [];
  const groups = groupTeams(teams);
  const ordered = [...groups.attention, ...groups.running, ...groups.done];
  const fromUrl = searchParams.get("team") ?? "";
  // 広い画面は詳細を横に並べるので、選んでいなければ一番上（要対応 → 進行中）を開いておく
  const selected = teams.some((t) => t.id === fromUrl) ? fromUrl : wide ? ordered[0]?.id ?? "" : "";
  const open = (id: string) => {
    const next = new URLSearchParams(searchParams);
    if (id) next.set("team", id); else next.delete("team");
    setSearchParams(next, { replace: !id });
  };
  const refresh = () => qc.invalidateQueries({ queryKey: ["commander-teams"] });
  const [doneOpen, setDoneOpen] = useState(false);

  if (isLoading) return <Skeleton className="h-24" />;

  const list = (
    <div data-room-list className="min-w-0">
      {teams.length === 0 && (
        <EmptyState>
          チームはありません。上の欄に一文で頼むだけで、チームリーダー（調べ・計画し・担い手へ振り・評価・統合・試験する AI）が進めます。
        </EmptyState>
      )}
      {groups.attention.length > 0 && (
        <section data-room-group="attention" aria-label="要対応" className="mb-4">
          <h2 className={GROUP_TITLE}><span className="text-amber-700 dark:text-amber-400">要対応</span><span className="num text-zinc-400">{groups.attention.length}</span></h2>
          <ul className="grid gap-2">
            {groups.attention.map((t) => (
              <AttentionCard key={t.id} team={t} selected={t.id === selected} onOpen={() => open(t.id)} onChanged={refresh} onHandoff={onHandoff} />
            ))}
          </ul>
        </section>
      )}
      {groups.running.length > 0 && (
        <section data-room-group="running" aria-label="進行中" className="mb-4">
          <h2 className={GROUP_TITLE}>進行中<span className="num text-zinc-400">{groups.running.length}</span></h2>
          <ul className="grid gap-2">
            {groups.running.map((t) => <RunningRow key={t.id} team={t} selected={t.id === selected} onOpen={() => open(t.id)} expert={expert} />)}
          </ul>
        </section>
      )}
      {groups.done.length > 0 && (
        <section data-room-group="done" aria-label="終わった" className="mb-4">
          <button type="button" data-room-done-toggle aria-expanded={doneOpen} onClick={() => setDoneOpen((v) => !v)}
            className={`${GROUP_TITLE} min-h-11 w-full items-center text-left`}>
            終わった<span className="num text-zinc-400">{groups.done.length}</span>
            <IconChevronRight className={`ml-auto text-zinc-400 transition-transform ${doneOpen ? "rotate-90" : ""}`} />
          </button>
          {(doneOpen || groups.done.some((t) => t.id === selected)) && (
            <ul className="grid gap-0.5">
              {groups.done.map((t) => <DoneRow key={t.id} team={t} selected={t.id === selected} onOpen={() => open(t.id)} />)}
            </ul>
          )}
        </section>
      )}
    </div>
  );

  const detail = selected ? (
    <section data-room-detail={selected} aria-label="チームの詳細" className={wide ? "min-w-0 rounded-2xl border border-zinc-200 p-4 dark:border-zinc-800" : "min-w-0"}>
      <TeamView key={selected} consoles={consoles} cliName={cliName} onOpenConsole={onOpenConsole}
        teamId={selected} onBack={wide ? undefined : () => open("")} onSelect={open} />
    </section>
  ) : null;

  // 狭い画面: 詳細を開いたら 1 画面にする（一覧へは ← で戻る）
  if (!wide && detail) return <div data-nexarch-room data-room-layout="detail">{detail}</div>;
  return (
    <div data-nexarch-room data-room-layout={wide ? "split" : "list"}>
      <RoomAsk onAsked={(id) => { void refresh(); open(id); }} />
      <RoomGauges teams={teams} onOpenAccounts={onOpenAccounts} />
      {wide && detail ? (
        <div className="grid min-w-0 grid-cols-[minmax(300px,360px)_minmax(0,1fr)] items-start gap-4">{list}{detail}</div>
      ) : list}
    </div>
  );
}
