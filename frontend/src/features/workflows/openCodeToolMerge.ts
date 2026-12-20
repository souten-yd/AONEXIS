/** 届いた道具の更新を今の行へ重ねる。再接続・取りこぼしの読み直しで古い更新が後から届いても、行を戻さない:
 *  最後に動いた時刻は大きいほうを残し（古い値・無い値で消さない）、終わった行を実行中へ戻さない。
 *  2026-12-19 利用者: 子エージェントの「N 分動きがありません」が出たり消えたりした。 */
export interface ChildStep {
  id: string;
  name: string;
  title: string;
  status: "running" | "completed" | "failed";
  started_at?: number;
  ended_at?: number;
}

/** 子エージェント（Task）の動き。会話サーバーが 1 秒に 1 回まとめて流す */
export interface ChildActivity {
  steps: ChildStep[];
  steps_dropped?: number;
  text?: string;
  thinking?: boolean;
  todos?: { content: string; status: string }[];
}

interface Mergeable {
  status: "running" | "completed" | "failed";
  last_active_at?: number;
  ended_at?: number;
  output?: string;
  child?: ChildActivity;
  /** 裏の子がモデルの順番待ちをしているとき（会話サーバーが付ける）。外れたら消える */
  waiting?: { slots: number; busy: number; waiting: number };
}

/** 子の steps は id で合わせる。同じ id は終わった側（なければ新しい側）を残し、終わった道具を実行中へ戻さない。
 *  文章・todo は新しい更新（最後に動いた時刻が戻っていないもの）のものを使う。 */
export function mergeChild(prev: ChildActivity | undefined, next: ChildActivity | undefined, newer = true): ChildActivity | undefined {
  if (!prev || !next) return next ?? prev;
  const byId = new Map<string, ChildStep>();
  for (const step of prev.steps) byId.set(step.id, step);
  for (const step of next.steps) {
    const known = byId.get(step.id);
    byId.set(step.id, known && known.status !== "running" && step.status === "running" ? known : { ...known, ...step });
  }
  const steps = [...byId.values()].sort((a, b) => (a.started_at ?? 0) - (b.started_at ?? 0));
  const latest = newer ? next : prev;
  return {
    ...latest,
    steps,
    steps_dropped: Math.max(prev.steps_dropped ?? 0, next.steps_dropped ?? 0),
    text: latest.text,
    thinking: latest.thinking,
    todos: latest.todos ?? (newer ? prev.todos : next.todos),
  };
}

export function mergeTool<T extends Mergeable>(prev: T, next: T): T {
  const merged: T = { ...prev, ...next };
  const last = Math.max(prev.last_active_at ?? 0, next.last_active_at ?? 0);
  if (last) merged.last_active_at = last;
  if (prev.status !== "running" && next.status === "running") {
    merged.status = prev.status;
    if (prev.ended_at !== undefined) merged.ended_at = prev.ended_at;
    if (prev.output !== undefined) merged.output = prev.output;
  }
  if (!next.waiting) delete merged.waiting;   // 行は毎回まるごと届く。無ければ順番待ちは終わった
  if (prev.child || next.child) {
    const newer = (next.last_active_at ?? 0) >= (prev.last_active_at ?? 0);
    merged.child = mergeChild(prev.child, next.child, newer);
  }
  return merged;
}
