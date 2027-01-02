/** チームを動かす機械（この機械か、登録して許可をもらった手元の機械）。約束は docs/remote-teams.md。
 *
 * ほかに任せられる機械が無ければ選択を出さず、今までと同じ見た目のまま。使えない機械は名前と理由を出して選べなくする。
 * 操作（答える・止める・取り込む）はどこで動いていても同じ。ここが足すのは「どこで・いまどの段か・つながっているか」だけ。 */
import { createContext, useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { MOOD, moodOf } from "../machines/mood";
import { useRests } from "../machines/machines";
import { fetchTeamMachines, TEAM_MACHINES_KEY, type RemoteTeam, type Team, type TeamMachines } from "../../api/commander";

export function useTeamMachines(enabled = true): TeamMachines | undefined {
  // 許可を待つ間だけ短い間で読み直す（許可されると、入口がひとりでに出る）。ほかの画面から戻ったときは、古ければ読み直す
  const { data } = useQuery({ queryKey: TEAM_MACHINES_KEY, queryFn: fetchTeamMachines, enabled, staleTime: 30_000, retry: false,
    refetchInterval: (q) => (q.state.data?.waiting ? 4_000 : false), refetchOnWindowFocus: (q) => (q.state.data?.waiting ? "always" : true) });
  return data?.machines ? data : undefined;
}

/** その機械（空はこの機械）で動かせない理由。動かせれば空。closed: 手元の LLM だけのチーム（守る会話・閉じたチーム）。 */
export function machineProblem(all: TeamMachines, id: string, closed: boolean): string {
  const row = id ? all.machines.find((m) => m.id === id) : all.here;
  return !row ? "この機械は登録されていません" : closed ? row.closed_reason : row.reason;
}

/** チームを動かせる機械が 1 つでもあるか。 */
export const canRunTeams = (all: TeamMachines | undefined, closed: boolean) =>
  Boolean(all && ["", ...all.machines.map((m) => m.id)].some((id) => !machineProblem(all, id, closed)));

/** 任せる先の選択。利用者が選ぶまでは、前に任せようとした機械 → おすすめ → 動かせる機械 の順で決めておく。 */
export function useMachineChoice(closed: boolean, before = "") {
  const all = useTeamMachines();
  const [picked, setPicked] = useState<string | null>(null);
  const others = all?.machines ?? [];
  const first = all && [before || all.recommended, all.recommended, "", ...others.map((m) => m.id)].find((id) => !machineProblem(all, id, closed));
  const value = picked ?? first ?? "";
  return { all, value, choose: setPicked, name: others.find((m) => m.id === value)?.name ?? "" };
}

const SELECT = "min-h-11 min-w-0 max-w-full rounded-xl border border-zinc-300 bg-white px-2 text-xs dark:border-zinc-700 dark:bg-zinc-900";

export function MachineSelect({ all, value, onChange, closed = false, label = "動かす機械", disabled }: {
  all: TeamMachines | undefined; value: string; onChange: (id: string) => void; closed?: boolean; label?: string; disabled?: boolean;
}) {
  const id = useId();
  const rests = useRests(!!all?.machines.some((m) => m.asleep));
  if (!all?.machines.length) return null;
  const option = (machine: string, name: string, note = "") => {
    const problem = machineProblem(all, machine, closed);
    return <option key={machine} value={machine} disabled={Boolean(problem)}>{name}{problem ? "（使えません）" : note}</option>;
  };
  const problems = [["", "この機械"], ...all.machines.map((m) => [m.id, m.name])]
    .map(([machine, name]) => [name, machineProblem(all, machine, closed)]).filter(([, problem]) => problem);
  return (
    <div data-team-machine className="min-w-0">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2">
        <label htmlFor={id} className="shrink-0 text-xs font-semibold text-zinc-600 dark:text-zinc-300">{label}</label>
        <select id={id} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} className={`${SELECT} w-0 flex-1`}>
          {option("", "この機械")}
          {all.machines.map((m) => option(m.id, m.name, m.busy ? "（使用中）" : m.asleep ? `（${MOOD[moodOf("asleep", rests.get(m.id)?.rest)].word}。起こしてから始めます）` : ""))}
        </select>
      </div>
      {problems.map(([name, problem]) => (
        <p key={name} data-team-machine-problem className="mt-0.5 break-words text-[11px] text-zinc-500 dark:text-zinc-400">{name}: {problem}</p>
      ))}
    </div>
  );
}

/** 止めると決めたが、まだ止まっていない間の 1 行。 */
const stoppingLine = (r: RemoteTeam) => (r.step === "running" || r.lost ? `${r.name} が次に起きた時に止めます` : `${r.name}: 止めています`);

/** 「止める」の代わりに「再開」を出すか（止めると決めて、相手が起きるのを待っている）。 */
export const waitsToStop = (team: Team) => Boolean(team.remote?.stopping && team.remote.step === "running");

const mb = (bytes: number) => Math.max(1, Math.round(bytes / 1_000_000));

/** 動かしている機械と、いまの段（短い 1 行）。この機械のチームなら空。 */
export function remoteLine(team: Team, now = Date.now() / 1000): string {
  const r = team.remote;
  if (!r) return "";
  if (r.stopping) return stoppingLine(r);
  if (r.lost) {
    const minutes = Math.floor((now - r.seen) / 60);
    return `${r.name} とつながりません${r.seen ? `（最後に見たのは ${minutes < 1 ? "1 分以内" : minutes < 120 ? `${minutes} 分前` : `${Math.floor(minutes / 60)} 時間前`}）` : ""}`;
  }
  if (r.step === "running") return `${r.name} で動いています`;
  const size = r.done != null && r.total && r.total > 1_000_000 ? ` ${mb(r.done)}/${mb(r.total)} MB` : "";
  return `${r.said?.startsWith(r.name) ? "" : `${r.name}: `}${r.said || "用意しています"}${size}`;
}

/** 機械の様子と、利用者に知らせること（受け取れなかった変更・渡さなかった物）。この機械のチームなら何も出さない。 */
export function RemoteNote({ team, className = "" }: { team: Team; className?: string }) {
  const r = team.remote;
  if (!r) return null;
  const done = (team.leader_run?.status ?? team.room?.leader_status) !== "running" && r.step === "running" && !r.lost;
  return (
    <div data-team-remote={r.machine} className={`min-w-0 break-words text-xs text-zinc-600 dark:text-zinc-300 ${className}`}>
      <p className={r.lost || r.stopping ? "font-semibold text-amber-800 dark:text-amber-300" : ""}>{done ? `${r.name} で動かしました` : remoteLine(team)}</p>
      {r.stopping && <p data-team-remote-stopping className="mt-0.5">止めるためだけには起こしません。{waitsToStop(team) && "続けるなら「再開」を押してください。"}</p>}
      {r.lost && !r.stopping && <p className="mt-0.5">チームは相手の側で続いています。つながると、続きを自動で受け取ります。（{r.lost}）</p>}
      {r.problem && <p data-team-remote-problem className="mt-0.5 font-semibold text-amber-800 dark:text-amber-300">{r.problem}</p>}
      {r.uncommitted && <p className="mt-0.5">コミットしていない変更も、いっしょに渡しました。</p>}
      {r.left_out.length > 0 && <p className="mt-0.5">渡していない物: {r.left_out.slice(0, 5).join("・")}{r.left_out.length > 5 ? ` ほか ${r.left_out.length - 5} 件` : ""}</p>}
    </div>
  );
}

/** ほかの機械で動くチームの画面の中では、担い手の一覧をその機械の物にする（値はチームの id。この機械なら空）。 */
export const FarTeamContext = createContext("");
