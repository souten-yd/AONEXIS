/** 相手の機械で最後に見た一覧（名前だけ）。寝ているときに薄く出す。このブラウザの中だけに置き、ログアウトで消す。 */
import { dropMachineClients } from "../../api/queryClient";
import { useAuth } from "../../stores";

export interface SeenRow { id: string; name: string; detail?: string; folder?: boolean; at?: string }
export interface Seen { at: number; rows: SeenRow[] }

const PREFIX = "cd-seen:";
const MAX_ROWS = 60;
const MAX_LISTS = 16;
const keyOf = (machine: string, kind: string) => `${PREFIX}${useAuth.getState().user?.id ?? 0}:${machine}:${kind}`;
const mine = () => Object.keys(localStorage).filter((key) => key.startsWith(PREFIX));

export function recall(machine: string, kind: string): Seen | null {
  try {
    const seen = JSON.parse(localStorage.getItem(keyOf(machine, kind)) ?? "null") as Seen | null;
    return seen && Array.isArray(seen.rows) ? seen : null;
  } catch {
    return null;
  }
}

/** 書いたばかりの答え（同じ答えを書き直さないための控え）。答えの全体を指すので、覚える一覧と同じ数までしか持たない。 */
const saved = new Map<string, unknown>();
const MAX_SAVED = 32;

/** 読めた一覧を覚える。同じ答えでは書き直さない（描き直しのたびに呼んでよい）。 */
export function remember<T>(machine: string, kind: string, data: T | undefined, rows: (data: T) => SeenRow[]): void {
  if (!machine || data === undefined) return;
  const key = keyOf(machine, kind);
  if (saved.get(key) === data) return;
  saved.delete(key);                                       // 入れ直して、新しい方へ
  saved.set(key, data);
  for (const old of saved.keys()) { if (saved.size <= MAX_SAVED) break; saved.delete(old); }
  try {
    localStorage.setItem(key, JSON.stringify({ at: Date.now(), rows: rows(data).slice(0, MAX_ROWS) }));
    // 開いたフォルダの分だけ増えるので、古い物から捨てる
    const lists = mine().filter((key) => key.includes(`:${machine}:files:`));
    if (lists.length > MAX_LISTS) lists.map((key) => ({ key, at: (JSON.parse(localStorage.getItem(key) ?? "{}") as Partial<Seen>).at ?? 0 }))
      .sort((a, b) => a.at - b.at).slice(0, lists.length - MAX_LISTS).forEach(({ key }) => localStorage.removeItem(key));
  } catch {
    /* 覚えられなくても使える */
  }
}

/** この機械を、前に開いたことがあるか（許可を取り消された機械の行を残すため）。 */
export const wasSeen = (machine: string) => {
  try {
    return mine().some((key) => key.startsWith(keyOf(machine, "")));
  } catch {
    return false;
  }
};

/** ログアウトのとき: ほかの機械の控えと、覚えた一覧を消す。 */
export function forgetMachines(): void {
  dropMachineClients();
  saved.clear();
  try {
    mine().forEach((key) => localStorage.removeItem(key));
  } catch {
    /* 消せる物が無い */
  }
}
