import { api } from "./client";

/** Add-on の agent tool（MCP）実行。job の kind は
 *  `addon.agent_tool.{addon_id}.{contribution_id}` という形で作られる。 */
export const AGENT_TOOL_KIND_PREFIX = "addon.agent_tool.";

export interface AgentToolJob {
  id: string;
  kind: string;
  /** `{addon_id}: {contribution_id}` の形で作られる。 */
  title: string;
  status: string;
  error: string;
  created_at?: number | null;
  finished_at?: number | null;
}

/** kind は前方一致なので、この prefix だけで add-on ツールの実行を絞り込める。 */
export const listAgentToolJobs = (limit = 20) =>
  api<AgentToolJob[]>(
    `/jobs?kind=${encodeURIComponent(AGENT_TOOL_KIND_PREFIX)}&limit=${limit}`,
  );

/** 機械へ配ったコマンド（backend/app/work/uses.py）の Job。進み具合に、動かしている機械の名前と「終わった数 / 全部の数」が入る。 */
export const WORK_JOB_KIND = "work.run";
export interface WorkProgress { status?: string; completed?: number | null; total?: number | null; machines?: string }

/** ほかの機械から頼まれて、この機械で動いている物（ホームの要約だけに入る。progress.status に「だれから · 何を」）。 */
export const LENT_KIND = "lent";
/** 借りている Add-on の Job の進み具合。machine は動かしている機械、lost はつながらない間（status に理由）。 */
export interface BorrowedProgress { machine?: string; lost?: boolean; status?: string }

/** 「3 / 8 · 推論 PC・この機械」（狭い画面で切れても数が残る順）。起こしている間などは、その様子を先に出す。 */
export function workProgressText(progress: WorkProgress | undefined): string {
  const count = progress?.total ? `${progress.completed ?? 0} / ${progress.total}` : "";
  const said = progress?.status && progress.status !== `${progress.machines} で動かしています` ? progress.status : progress?.machines;
  return [count, said].filter(Boolean).join(" · ") || "順番を待っています";
}

/** job の kind から add-on とツールを取り出す。
 *
 *  title でも同じ情報は取れるが、add-on 側が自由に付けられる文字列なので、
 *  表示の分解には kind を使う。addon_id には `.` を含められないので、
 *  prefix を外した後の最初の `.` までが add-on になる。 */
export function splitAgentToolKind(kind: string): { addon: string; tool: string } {
  const rest = kind.startsWith(AGENT_TOOL_KIND_PREFIX)
    ? kind.slice(AGENT_TOOL_KIND_PREFIX.length)
    : kind;
  const cut = rest.indexOf(".");
  return cut < 0
    ? { addon: rest, tool: "" }
    : { addon: rest.slice(0, cut), tool: rest.slice(cut + 1) };
}
