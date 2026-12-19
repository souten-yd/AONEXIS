/** 届いた道具の更新を今の行へ重ねる。再接続・取りこぼしの読み直しで古い更新が後から届いても、行を戻さない:
 *  最後に動いた時刻は大きいほうを残し（古い値・無い値で消さない）、終わった行を実行中へ戻さない。
 *  2026-12-19 利用者: 子エージェントの「N 分動きがありません」が出たり消えたりした。 */
interface Mergeable {
  status: "running" | "completed" | "failed";
  last_active_at?: number;
  ended_at?: number;
  output?: string;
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
  return merged;
}
