/** AI アシスタントの一覧に、ほかの機械の会話とプロジェクトを並べるための読み取り（docs/one-desk.md）。
 *  使える機械が手元だけのときは何も読まず、空を返す。 */
import { useMemo } from "react";
import { useMachine, type Machine } from "../../api/machine";
import { HERE_NAME, useMachines, useOnMachines, type MachineView } from "../machines/machines";
import { remember } from "../machines/seen";
import { historyTime, type ConversationSummary } from "./ConversationHistory";

export interface CodeProjects { root: string; projects: { name: string; path: string; git: boolean; /** 前に選んで使ったモデル */ model?: string }[] }

/** 会話の一覧を読む。相手の物は、寝ている間に薄く出せるように題名を覚える。 */
export async function readChats(machine: Machine): Promise<ConversationSummary[]> {
  const list = await machine.api<ConversationSummary[]>("/chat/conversations");
  remember(machine.id, "chats", list, (rows) => rows.map((row) => ({ id: row.id, name: row.title, at: row.updated_at })));
  return list;
}

/** 今の画面の機械のほかに、今すぐ読める機械（手元は空の id）と、読めない機械。 */
function useElsewhere() {
  const machine = useMachine();
  const { others } = useMachines();
  return useMemo(() => {
    const rest = others.filter((item) => item.id !== machine.id);
    return { machine, ids: [...(machine.here ? [] : [""]), ...rest.filter((item) => item.state === "ready").map((item) => item.id)],
      away: rest.filter((item) => item.state !== "ready"), names: new Map(others.map((item) => [item.id, item.name])) };
  }, [machine, others]);
}

/** 今の機械の会話に、ほかの機械の会話を新しい順で混ぜる。どの行にも、置いてある機械の id（on）を付ける。 */
export function useAllConversations(mine: ConversationSummary[] | undefined): { rows: ConversationSummary[] | undefined; away: MachineView[] } {
  const { machine, ids, away } = useElsewhere();
  const lists = useOnMachines<ConversationSummary[]>(ids, (on) => ({
    queryKey: ["chat-conversations"], queryFn: () => readChats(on), staleTime: 15_000, retry: false,
  }));
  // 答えが替わったときだけ並べ直す（描き直しのたびに全部の行を作らない）
  const read = lists.map(({ id, result }) => `${id}:${result.dataUpdatedAt}`).join(" ");
  const rows = useMemo(() => {
    const others = lists.flatMap(({ id, result }) => (result.data ?? []).map((row) => ({ ...row, on: id })));
    if (!mine || !others.length) return mine;
    return [...mine.map((row) => ({ ...row, on: machine.id })), ...others]
      .sort((a, b) => historyTime(b.updated_at) - historyTime(a.updated_at));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mine, machine, read]);
  return { rows, away };
}

/** 作業場所に選べる、ほかの機械のプロジェクト。 */
export function useProjectsElsewhere(enabled: boolean, homeCode: boolean): { on: string; name: string; projects: CodeProjects["projects"] }[] {
  const { ids, names } = useElsewhere();
  const lists = useOnMachines<CodeProjects>(enabled ? ids.filter((id) => id || homeCode) : [], (on) => ({
    queryKey: ["opencode-projects"], queryFn: () => on.api<CodeProjects>("/opencode/projects"), staleTime: 30_000, retry: false,
  }));
  return lists.filter(({ result }) => result.data).map(({ id, result }) => ({ on: id, name: id ? names.get(id) ?? id : HERE_NAME, projects: result.data!.projects }));
}
