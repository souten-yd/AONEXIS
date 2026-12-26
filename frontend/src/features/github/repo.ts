/** GitHub の画面（携帯・1360px 未満の一覧と、PC の机）が共に使う型と表示の決まり。 */
export interface RepoStatus {
  ok: boolean;
  error?: string;
  branch?: string;
  commit?: string;
  commit_time?: number | null;
  commit_message?: string;
  dirty?: boolean;
}

export interface Repo {
  id: number;
  name: string;
  url: string;
  path: string;
  status: RepoStatus;
}

export interface LogEntry {
  sha: string;
  time: number | null;
  message: string;
}

export function timeAgo(ts?: number | null): string {
  if (!ts) return "";
  const s = Date.now() / 1000 - ts;
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))} 分前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 時間前`;
  return `${Math.floor(s / 86400)} 日前`;
}
