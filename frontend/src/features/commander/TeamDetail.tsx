/** 管制室の中のチームの詳細（案 E の段 2）: 進み具合・やり取り・成果・設定 の 4 つのタブ。
 *
 * 作り直す前は 1 本の長い縦の流れ（頼む欄 → 段の図 → 計画 → 担い手 → 出来事 → 要対応 → 詳しく → 結果 → 板）で、
 * スマホでは「再開」「取り込む」が何画面も下にあった。設定はチームの「…」に 18 項目が並んでいた。
 * - 要対応（質問・止まった）はタブの上に常に出す（どのタブを見ていても気づける）。
 * - 進み具合 = 実行中の帯（止めるは確認つき）・段の図・計画の流れ・担い手。エキスパートで板。
 * - やり取り = 依頼・計画・質問と答え・出来事・伝える／頼み足す。
 * - 成果 = 結果（取り込むは確認つき）・作業場所・資料。エキスパートでチームリーダーの詳細。
 * - 設定 = 見出しごとのスイッチ（TeamSettings）。「…」に残すのは、会話を開く・Project Lab で開く・名前を変える。
 * 部品（TeamMission・LeaderTimeline の各部・板・シート）は作り直す前の画面と同じ物を使う（TeamView が渡す）。 */
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { updateTeam, type Team } from "../../api/commander";
import { BottomSheet, DropdownMenu, IconButton, primaryButtonClass, SegmentedTabs } from "../../components/ui";
import { IconChevronLeft, IconDots, IconPlus } from "../../components/icons";
import { useToasts } from "../../stores";
import {
  ExpertDetails, LeaderAsk, LeaderAttention, LeaderNoteFor, LeaderProgress, LeaderRequest, LeaderRunBand, PlanSection, ResultSection,
} from "./LeaderTimeline";
import { RemoteNote } from "./TeamMachine";
import { TeamSettings, type TeamSheetOpeners } from "./TeamSettings";

type Tab = "progress" | "talk" | "result" | "settings";
const inputClass = "min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const SECTION = "mb-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-700";
const SECTION_TITLE = "mb-1.5 text-xs font-semibold text-zinc-500 dark:text-zinc-400";

function RenameSheet({ team, onClose, onSaved }: { team: Team; onClose: () => void; onSaved: () => void }) {
  const show = useToasts((s) => s.show);
  const [name, setName] = useState(team.name);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    try {
      await updateTeam(team.id, { name: name.trim() });
      onSaved();
      show("名前を変えました");
      onClose();
    } catch (e) {
      show(e instanceof Error ? e.message : "変えられませんでした", "error");
      setBusy(false);
    }
  };
  return (
    <BottomSheet title="名前を変える" onClose={onClose}>
      <label className="mb-1 block text-xs font-medium text-zinc-600 dark:text-zinc-300" htmlFor="team-rename">チームの名前（40 文字まで）</label>
      <input id="team-rename" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} className={inputClass} />
      <button type="button" disabled={busy || !name.trim() || name.trim() === team.name} onClick={() => void save()} className={`mt-4 w-full ${primaryButtonClass}`}>保存</button>
    </BottomSheet>
  );
}

/** 答え終わった質問（やり取りの記録）。 */
function AnsweredQuestions({ team }: { team: Team }) {
  const answered = (team.questions ?? []).filter((q) => q.answer !== null);
  if (answered.length === 0) return null;
  return (
    <section data-team-answered className={SECTION}>
      <h3 className={SECTION_TITLE}>質問と答え</h3>
      <ul className="grid gap-2 text-sm">
        {answered.map((q) => (
          <li key={q.id} className="min-w-0">
            <p className="break-words text-zinc-600 dark:text-zinc-300">{q.question}</p>
            <p className="mt-0.5 break-words font-medium">→ {q.answer}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function TeamDetail({
  team, expert, onBack, onChanged, mission, place, draftNote, board, sheets, leaderDriven, open,
}: {
  team: Team; expert: boolean; onBack?: () => void; onChanged: () => void;
  mission: ReactNode; place: ReactNode; draftNote: ReactNode; board: ReactNode; sheets: ReactNode; leaderDriven: boolean;
  open: TeamSheetOpeners;
}) {
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>("progress");
  const [renaming, setRenaming] = useState(false);
  const running = team.leader_run?.status === "running";
  const landable = Boolean(team.result?.can_land && !team.result.landed);
  const conversation = team.origin?.conversation_id;
  const menu = [
    ...(conversation ? [{ label: "依頼した会話を開く", onSelect: () => navigate(`/assistant?conversation=${encodeURIComponent(conversation)}`) }] : []),
    ...(team.workdir_folder ? [{ label: "Project Lab で開く", onSelect: () => navigate(`/project-lab?project=${encodeURIComponent(team.workdir_folder ?? "")}`) }] : []),
    { label: "名前を変える", onSelect: () => setRenaming(true) },
  ];

  return (
    <div data-team-view data-team-detail={tab}>
      <div className="mb-2 flex min-w-0 items-center gap-2">
        {onBack && (
          <button type="button" data-team-back onClick={onBack} aria-label="一覧へ戻る" title="一覧へ戻る"
            className="-ml-2 grid h-11 w-11 shrink-0 place-items-center rounded-full text-xl text-zinc-600 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-800">
            <IconChevronLeft />
          </button>
        )}
        <h2 className="min-w-0 flex-1 truncate text-base font-semibold" data-team-name>{team.name}</h2>
        <DropdownMenu ariaLabel="チームの操作" trigger={<IconDots />} items={menu} />
      </div>

      {/* 要対応はタブの上に常に出す（質問・チームリーダーが止まった・仕事が止まった） */}
      <LeaderAttention team={team} expert={expert} onChanged={onChanged} onHandoff={open.handoff} stuckAlways />
      {draftNote}
      <RemoteNote team={team} className="mb-3" />

      <SegmentedTabs
        ariaLabel="チームの表示"
        tabs={[["progress", "進み具合"], ["talk", "やり取り"], ["result", landable ? "成果 ●" : "成果"], ["settings", "設定"]] as const}
        value={tab} onChange={setTab} className="mb-3"
      />

      {tab === "progress" && (
        <div data-team-tab="progress">
          <LeaderRunBand team={team} expert={expert} onChanged={onChanged} confirm />
          {mission}
          {(expert || !leaderDriven) && !team.machine && (
            <div className="mb-3 flex justify-end">
              <IconButton variant="primary" label="＋ タスク" onClick={open.task}><IconPlus /></IconButton>
            </div>
          )}
          {board}
        </div>
      )}

      {tab === "talk" && (
        <div data-team-tab="talk">
          <LeaderRequest team={team} />
          <PlanSection team={team} expert={expert} />
          <AnsweredQuestions team={team} />
          <LeaderProgress team={team} expert={expert} limit={expert ? 200 : 50} title="出来事" />
          {!team.leader_run && !team.plan && <p className="mb-3 text-sm text-zinc-500">まだやり取りはありません。下の欄から頼むと始まります。</p>}
          {/* 走っている間は「伝える」（次の確認で読む）。止まっていれば、このチームへ頼み足す */}
          <LeaderNoteFor team={team} onChanged={onChanged} />
          {!running && !team.draft && <LeaderAsk team={team} addOnly onAsked={() => onChanged()} />}
        </div>
      )}

      {tab === "result" && (
        <div data-team-tab="result">
          {team.result
            ? <ResultSection team={team} expert={expert} onChanged={onChanged} confirm />
            : <p data-team-result-empty className="mb-3 rounded-xl border border-dashed border-zinc-300 p-3 text-sm text-zinc-500 dark:border-zinc-700">
                まだ結果はありません。終わると、ここに確認の合否・変更したファイル・「取り込む」が出ます。
              </p>}
          {place}
          {expert && <ExpertDetails team={team} />}
        </div>
      )}

      {tab === "settings" && (
        <div data-team-tab="settings">
          <TeamSettings team={team} expert={expert} onChanged={onChanged} open={open} onClosed={() => setTab("result")} />
        </div>
      )}

      {sheets}
      {renaming && <RenameSheet team={team} onClose={() => setRenaming(false)} onSaved={onChanged} />}
    </div>
  );
}
