/** AI Commander（/commander）の API 呼び出し。Terminal のセッション（tmux）を印つきで使う。 */
import { api, ApiError } from "./client";

/** 閉じる・ロックの失敗を画面の日本語にする（409 はロック中の決まりの文言）。 */
export function commanderErrorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.status === 409) return "ロック中です。先にロックを外してください";
  return error instanceof Error ? error.message : fallback;
}

export interface CommanderCli {
  id: string;
  name: string;
  executable: string;
  installed: boolean;
  /** アカウントを分けられる CLI か（gemini は false）。 */
  multi_account: boolean;
  /** "controldeck-opencode" は AONEXIS の OpenCode を OpenCode 画面の API 設定で開く。 */
  connector?: string;
}

export interface CommanderAccount {
  name: string;
  default: boolean;
  /** null は「判定しない」（OpenCode・Gemini は C1 では判定しない）。 */
  logged_in: boolean | null;
  /** 画面の名前（既定のアカウントにも付けられる）。空なら付けていない。 */
  label: string;
  /** 既定の見せ方（OpenCode の接続は「モデル名（提供元）」など）。 */
  title?: string;
  usage?: CommanderUsage | null;
  /** ログインしている名前（Claude は**伏せた**メール、Codex はログインの方法）。生のメールは API が返さない。 */
  login_name?: string;
  /** 同じ CLI の別のアカウントと同じアカウントにログインしている（ハッシュで比べた結果。両方に付く）。 */
  duplicate_login?: boolean;
  /** 同じアカウントの先頭の名前（自分が先頭なら空）。使用率は先頭にだけ出す。 */
  same_login_as?: string;
  /** このアカウントを使っているコンソールの数・チームの担い手（メンバー・役割）の数。 */
  in_use?: { consoles: number; team_slots: number };
  /** Claude: アカウントの設定の statusline（ours=Nexarch が使用率を取る・other=利用者の別のもの・none）。 */
  usage_statusline?: "ours" | "other" | "none";
}

/** アカウントの見せ方: 画面の名前 → ログインの名前（メール）→ 接続の見せ方 → 既定／フォルダの名前。 */
/** 新しいアカウントの内部の名前（フォルダ名。英小文字・数字・-）。使われていない account-2, account-3… を返す。
 *  表示はログインしたメールアドレス（login_name）なので、利用者は名前を入れない（2026-11-28）。 */
export function nextAccountName(existing: string[]): string {
  const used = new Set(existing);
  for (let n = 2; n < 1000; n += 1) {
    const name = `account-${n}`;
    if (!used.has(name)) return name;
  }
  return `account-${Date.now() % 100000}`;
}

export function accountTitle(name: string, label?: string, long = false, title?: string, login?: string): string {
  if (label) return label;
  if (login) return login;
  if (long && title) return title;
  if (name === "default") return long ? "既定のアカウント（普段の設定）" : "既定";
  return name;
}

/** コンソール = Terminal のセッション + 印（commander_*）。一覧は生きているか・最後に動いた時刻も持つ。 */
export interface CommanderConsole {
  id: string;
  name: string;
  created_at: number;
  attached: boolean;
  persistent: boolean;
  engine: "v1" | "v2-lab";
  program: string;
  cwd: string;
  pid: number;
  activity_at: number;
  alive: boolean;
  workload: "idle" | "running";
  commander_cli: string;
  commander_account: string;
  commander_account_label?: string;
  /** そのアカウントのログインの名前（Claude は伏せたメール）。 */
  commander_login_name?: string;
  commander_label?: string;
  /** cwd が CodeDEV の作業場所なら、その表示名（フォルダ名の代わりに出す）。 */
  commander_workdir_name?: string;
  commander_role?: string;
  /** C2: 画面の文字から判定した状態（LLM なし）。 */
  commander_state?: CommanderState;
  /** 画面の飾りを除いた最後の行。 */
  commander_last_line?: string;
  /** 上限・エラーの行（上限で停止・エラーのとき）。 */
  commander_detail?: string;
  /** C3: 自動再開。"off" で止めている。resume_at は次に送る予定（unix 秒）。 */
  commander_autoresume?: string;
  commander_resume_at?: string;
  commander_resume_count?: string;
  /** そのコンソールだけの再開の文言（無ければ全体の設定）。 */
  commander_resume_message?: string;
  /** 5 時間・週の上限の使用率（Claude・Codex）。 */
  commander_usage?: CommanderUsage;
  commander_created_by?: string;
  /** ロック中は AONEXIS の画面から閉じられない（外から消されたら検知して開き直す）。 */
  commander_locked?: boolean;
}

export interface UsageWindow { used_percent: number; resets_at: number | null }
/** 5 時間・週の上限の使用率（アカウントごと）。 */
export interface CommanderUsage { context?: { used: number; limit: number } | null; five_hour: UsageWindow | null; seven_day: UsageWindow | null; updated_at?: number; source?: string }

export type CommanderState = "working" | "waiting" | "limited" | "error" | "exited";

export const STATE_LABEL: Record<CommanderState, string> = {
  working: "作業中", waiting: "入力待ち", limited: "上限で停止", error: "エラー", exited: "終了",
};

export interface OpenedConsole {
  id: string;
  name: string;
  persistent: boolean;
  engine: string;
  commander_cli: string;
  commander_account: string;
  commander_label: string;
}

export interface ConsolesOpenResult {
  opened: OpenedConsole[];
  not_opened: number;
  reason: string;
}

export interface OpenConsolesBody {
  cli: string;
  account: string;
  /** 既存のフォルダ。new_workspace を渡すときは空でよい。 */
  cwd: string;
  count: number;
  label: string;
  /** 新しい作業場所（自動の名前）を CodeDEV に作って開く。name が空なら自動の名前。 */
  new_workspace?: { name: string };
}

export async function fetchClis(): Promise<CommanderCli[]> {
  return (await api<{ clis: CommanderCli[] }>("/commander/clis")).clis;
}

export async function fetchAccounts(cli: string): Promise<CommanderAccount[]> {
  return (await api<{ accounts: CommanderAccount[] }>(`/commander/accounts/${encodeURIComponent(cli)}`)).accounts;
}

export async function fetchAccountsFull(cli: string): Promise<{ accounts: CommanderAccount[]; default_hidden: boolean }> {
  const body = await api<{ accounts: CommanderAccount[]; default_hidden?: boolean }>(`/commander/accounts/${encodeURIComponent(cli)}`);
  return { accounts: body.accounts, default_hidden: !!body.default_hidden };
}

export async function restoreDefaultAccount(cli: string): Promise<void> {
  await api<void>(`/commander/accounts/${encodeURIComponent(cli)}/default/restore`, { method: "POST" });
}

export async function createAccount(cli: string, name: string): Promise<CommanderAccount> {
  return api<CommanderAccount>(`/commander/accounts/${encodeURIComponent(cli)}`, {
    method: "POST",
    json: { name },
  });
}

export async function deleteAccount(cli: string, name: string): Promise<void> {
  await api<void>(`/commander/accounts/${encodeURIComponent(cli)}/${encodeURIComponent(name)}`, {
    method: "DELETE",
  });
}

export async function setAccountLabel(cli: string, name: string, label: string): Promise<{ name: string; label: string }> {
  return api(`/commander/accounts/${encodeURIComponent(cli)}/${encodeURIComponent(name)}/label`, {
    method: "PUT",
    json: { label },
  });
}

export async function setConsoleAutoResume(id: string, enabled: boolean): Promise<{ ok: boolean }> {
  return api(`/commander/consoles/${encodeURIComponent(id)}/autoresume`, { method: "PUT", json: { enabled } });
}

/** 担い手の指定。コンソール（kind・cli・account）とモデル（model・effort）を別々に持つ。空の model・effort は CLI の既定。 */
export interface Endpoint {
  kind: "headless" | "console";
  cli: string;
  account: string;
  model: string;
  effort: string;
  /** 能力（needs）が要る仕事のときだけ使う担い手（既定の implement の Codex。画像生成など）。 */
  only_if_needed?: boolean;
}
export const emptyEndpoint = (): Endpoint => ({ kind: "headless", cli: "claude", account: "default", model: "", effort: "" });

/** 役割（実装・レビューなど）。count は同時に呼ぶ最大数（1〜4）。chain は画面用（primary → secondary の順の今の状態）。 */
export interface TeamRoleDef {
  id: string;
  name: string;
  count: number;
  note: string;
  primary: Endpoint | null;
  secondary: Endpoint[];
  /** 使わせるスキルの id（null = 許可の範囲に入っている有効なスキル全部）。 */
  skills?: string[] | null;
  last_index?: number;
  chain?: { key: string; label: string; recovers_at: number | null }[];
  /** 今使える最初の endpoint の位置（0 = プライマリ）。全部回復待ちなら null。 */
  active_index?: number | null;
  running?: number;
  on_secondary?: boolean;
  primary_recovers_at?: number | null;
}

/** 役割のモデルの選択肢（サーバーが使えるモデルを前もって抜き出したもの）。
 * 選ぶと CLI・アカウント（接続）・モデル・考えるレベルがまとめて決まる。group は表示のまとまり。 */
export type ModelChoiceGroup = "local" | "opencode" | "openrouter" | "claude" | "codex" | "api" | "other";
export interface ModelChoice {
  id: string;
  label: string;
  group: ModelChoiceGroup | string;
  endpoint: Endpoint;
  efforts?: string[];
}
export interface ModelChoices {
  choices: ModelChoice[];
  note?: string;
}
/** team: ほかの機械で動くチームの id（その機械で選べる物を返す）。 */
export async function fetchModelChoices(team = ""): Promise<ModelChoices> {
  return api<ModelChoices>(`/commander/model-choices${team ? `?team=${encodeURIComponent(team)}` : ""}`);
}
export const MODEL_GROUP_LABEL: Record<string, string> = {
  local: "ローカル", opencode: "OpenCode（無料・Go）", openrouter: "OpenRouter",
  runpod: "RunPod（外部の GPU）", claude: "Claude", codex: "Codex", api: "API", other: "その他",
};
/** まとまりの並び（画面の選択肢の順）。知らないまとまりは後ろへ。 */
export const MODEL_GROUP_ORDER: readonly string[] = ["local", "runpod", "opencode", "openrouter", "claude", "codex", "api", "other"];

export interface ModelInfo { id: string; label: string; efforts: string[]; default_effort: string }
export interface ModelsInfo {
  cli: string;
  account: string;
  models: ModelInfo[];
  efforts: string[];
  free_input: boolean;
  default_model: string;
  source: string;
  note: string;
}
export async function fetchModels(cli: string, account: string): Promise<ModelsInfo> {
  return api<ModelsInfo>(`/commander/models?cli=${encodeURIComponent(cli)}&account=${encodeURIComponent(account)}`);
}

export interface CommanderSettings {
  resume_message: string;
  default_resume_message: string;
  /** 外から閉じられたロック中のコンソールを自動で開き直す（既定 true）。 */
  auto_restore?: boolean;
  default_leader?: Endpoint | null;
  default_roles?: TeamRoleDef[];
  /** チームの保存先（親フォルダ）。空なら未設定（CodeDEV に自動の作業場所）。 */
  team_root?: string;
}

export interface TeamDefaultsBody { default_leader?: Endpoint | null; default_roles?: TeamRoleDef[]; team_root?: string }
export async function putTeamDefaults(body: TeamDefaultsBody): Promise<CommanderSettings> {
  return api<CommanderSettings>("/commander/settings/team-defaults", { method: "PUT", json: body });
}

/** チームの設定の全体の既定。live は動いているチームにもすぐ届く項目、on_ask は次に頼むときから効く項目。 */
export interface TeamDefaultValues {
  autonomy: "high" | "ask"; web_research: boolean; auto_resume: boolean; notify: boolean;
  local_only: boolean; git_init: boolean; on_limit: OnLimit; max_parallel: number; local_parallel: number;
  swarm: boolean; swarm_max: number; swarm_day_tokens: number; swarm_task_tokens: number;
}
export interface TeamDefaultsView { values: TeamDefaultValues; builtin: TeamDefaultValues; live: string[]; on_ask: string[]; reached?: number }
export const TEAM_DEFAULT_VALUES_KEY = ["commander-team-default-values"] as const;
export async function fetchTeamDefaultValues(): Promise<TeamDefaultsView> {
  return api("/commander/settings/team-default-values");
}
export async function putTeamDefaultValues(values: Partial<TeamDefaultValues>): Promise<TeamDefaultsView> {
  return api("/commander/settings/team-default-values", { method: "PUT", json: values });
}
export async function fetchCommanderSettings(): Promise<CommanderSettings> {
  return api<CommanderSettings>("/commander/settings");
}

export async function putCommanderSettings(body: { resume_message?: string; auto_restore?: boolean }): Promise<CommanderSettings> {
  return api<CommanderSettings>("/commander/settings", { method: "PUT", json: body });
}

export async function setConsoleResumeMessage(id: string, message: string): Promise<{ ok: boolean }> {
  return api(`/commander/consoles/${encodeURIComponent(id)}/resume-message`, { method: "PUT", json: { message } });
}

export async function setUsageStatusline(name: string, enabled: boolean): Promise<{ usage_statusline: string }> {
  return api(`/commander/accounts/claude/${encodeURIComponent(name)}/usage-statusline`, { method: "PUT", json: { enabled } });
}

export async function fetchConsoles(): Promise<CommanderConsole[]> {
  return (await api<{ consoles: CommanderConsole[] }>("/commander/consoles")).consoles;
}

export async function openConsoles(body: OpenConsolesBody): Promise<ConsolesOpenResult> {
  return api<ConsolesOpenResult>("/commander/consoles", { method: "POST", json: body });
}

export async function closeConsole(id: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/commander/consoles/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** ロックの切り替え。ロック中は閉じる（単体・一括）が 409 になる。 */
export async function setConsoleLock(id: string, locked: boolean): Promise<{ ok: boolean; locked: boolean }> {
  return api<{ ok: boolean; locked: boolean }>(`/commander/consoles/${encodeURIComponent(id)}/lock`, {
    method: "PUT",
    json: { locked },
  });
}

/** ロックしていないコンソールをまとめて閉じる。ロック中は飛ばし、その数を返す。 */
export async function closeAllConsoles(): Promise<{ closed: number; skipped_locked: number }> {
  return api<{ closed: number; skipped_locked: number }>("/commander/consoles", { method: "DELETE" });
}

// ---- AI チーム（T1）: タスク板と、担当のコンソールへの送り込み ----

export type TeamRole = "leader" | "developer" | "reviewer" | "researcher" | "member";
export const TEAM_ROLES: ReadonlyArray<readonly [TeamRole, string]> = [
  ["leader", "リーダー"], ["developer", "開発"], ["reviewer", "レビュー"], ["researcher", "調査"], ["member", "メンバー"],
];
export const ROLE_LABEL: Record<TeamRole, string> = Object.fromEntries(TEAM_ROLES) as Record<TeamRole, string>;

export type TaskStatus = "todo" | "doing" | "review" | "done" | "rejected" | "blocked" | "dropped";

/** チームのメンバー。console は Nexarch のコンソール（session_id）、headless は CLI と接続だけ（画面なし。id）。
 * key は担当（assignee）に入れる識別子（サーバーが付ける）。 */
export interface TeamRunpodConfig { shape: "pod" | "serverless"; gpu_id: string; idle_min: number; hours: number; limit_usd: number | null }

export interface TeamMember {
  /** RunPod の API サーバー（OpenAI 互換）の担い手。モデルは Hugging Face の名前。 */
  runpod?: boolean;
  /** わかりやすいモデル名（例 GLM-5.3・Codex・ローカル LLM） */
  model_label?: string;
  session_id?: string;
  id?: string;
  key?: string;
  kind?: "console" | "headless";
  cli?: string;
  account?: string;
  label?: string;
  /** 箱（ネットワークの無い podman）で動く（Claude・Codex は常に箱。OpenCode は隔離の設定に従う）。 */
  boxed?: boolean;
  role: TeamRole;
  /** スウォームで（役割の雛形から）自動で増えた担い手。 */
  swarm?: boolean;
  model?: string;
  effort?: string;
  /** 役割から自動で作った枠（画面では役割の下にまとめる）。 */
  auto?: boolean;
  role_id?: string;
}
export const memberKey = (m: TeamMember): string => m.key ?? m.id ?? m.session_id ?? "";

export type OnLimit = "wait" | "handoff";

export interface RunUsage { input_tokens: number; output_tokens: number; cost_usd: number }
/** ヘッドレスの実行（今の実行）。 */
export interface TaskRun {
  run_id: string;
  status: "running" | "finished" | "limited" | "failed" | "stopped" | "interrupted";
  member: string;
  cli: string;
  started_at: number;
  ended_at?: number;
  elapsed?: number;
  /** 最後に出力が来た時刻（実行中だけ。画面の「N 分 出力なし」）。 */
  last_output_at?: number;
  last_line: string;
  progress: string[];
  usage: RunUsage | null;
  tail: string;
  exit_code: number | null;
  reset_at?: number | null;
  /** "box" = 箱で動かした（外への通信は許可した宛先だけ・守る資料と秘密は見えない）。 */
  sandbox?: string;
  failed_ops?: number;
  /** 例: 「失敗した操作 2 件」。 */
  failed_note?: string;
  reason?: string;
}
/** 実際にやった担い手の記録（何回目・誰・結果・時間・使用量）。 */
export interface TaskRunRecord {
  n: number;
  kind: "headless" | "console";
  member: string;
  cli: string;
  account: string;
  label: string;
  started_at: number;
  ended_at: number | null;
  seconds: number | null;
  result: string;
  usage: RunUsage | null;
  sandbox?: string;
}

export interface TaskReport { summary: string; changed_files: string[]; tests: string; verify?: string; remaining: string }

/** 確認のコマンド。cwd は作業場所の中の相対パス（省略なら作業場所の直下）。 */
export interface TaskCheck { command: string; cwd?: string }
/** Lean の形式検証（検証の段）。仕様の sha256 は仕事を振るときに固定される。 */
export interface LeanCheck { kind: "lean"; spec: string; proof: string; theorems: { theorem: string; statement: string }[]; spec_sha256?: string }
export type CheckSpec = string | TaskCheck | LeanCheck;
/** 確認のコマンドの本文（画面・実行結果の照合に使う。Lean は backend の lean_check.label と同じ文字列）。 */
export const checkCommand = (c: CheckSpec): string =>
  typeof c === "string" ? c
    : "kind" in c ? `lean_check ${c.proof}（仕様 ${c.spec}・定理 ${c.theorems.map((t) => t.theorem).join(", ")}）`
    : c.command;
/** 確認のコマンドの表示（作業フォルダがあれば添える）。 */
export const checkText = (c: CheckSpec): string => {
  const command = checkCommand(c);
  return typeof c === "string" || "kind" in c || !c.cwd ? command : `${command}（${c.cwd}）`;
};

/** machine は動いた機械の名前（古い結果には無い）。 */
export interface CheckRow { cmd: string; exit_code: number; seconds: number; tail: string; machine?: string }
export interface ChecksResult {
  status: "running" | "passed" | "failed" | "error";
  ran_at: number;
  results: CheckRow[];
  message?: string;
}

export interface TeamTask {
  /** 担当した（担当している）モデルのわかりやすい名前（最後の実行の担い手） */
  model_label?: string;
  id: number;
  title: string;
  goal: string;
  acceptance: string;
  files: string[];
  /** 確認のコマンド（Nexarch が担当の作業フォルダで実行して合否を決める）。文字列か、作業フォルダ付きの指定。 */
  checks?: CheckSpec[];
  /** 確認の結果。checks が無いタスクには無い。 */
  checks_result?: ChecksResult;
  /** 確認が落ちて自動で直させた回数（2 回まで）。 */
  attempts?: number;
  assignee: string;
  status: TaskStatus;
  report: TaskReport | null;
  created_at: number;
  updated_at: number;
  history: { at: number; event: string; by: string }[];
  /** 担当ファイルが他の未完了のタスクと重なる警告。 */
  warnings: string[];
  /** 担当のコンソールの状態。"closed" は閉じている、"" は担当なし。 */
  assignee_state?: CommanderState | "closed" | "";
  /** 作業中のタスクで、担当の画面に「完了報告:」がある。 */
  report_ready?: boolean;
  /** 報告があるが確認の結果が無い（または試験が空・なし）。 */
  unverified?: boolean;
  /** 見張りが「報告なしで止まった」と見つけた時刻。 */
  stalled_at?: number;
  /** 見張りが「上限で止まった」と見つけた時刻。 */
  limited_at?: number;
  /** ヘッドレスの今の実行。 */
  run?: TaskRun;
  runs?: TaskRunRecord[];
  /** 回復を待つ時刻（epoch 秒）。 */
  wait_until?: number;
  /** 役割（TeamRoleDef.id）。 */
  role?: string;
  /** "no_handoff" = 上限で止まり、引き継ぎ先が無い（引き継ぎ先を選ぶと再開）。 */
  blocked_reason?: string;
  /** T3c: チームリーダーが振った仕事。段（explore・implement・review・hard）・計画の項目・worktree のブランチ。 */
  leader_managed?: boolean;
  tier?: LeaderTier;
  item_id?: string;
  branch?: string;
  /** スウォーム: 親子・依存・fanout（候補と採用）・受け渡し。 */
  parent_id?: number;
  depends_on?: number[];
  split?: { children: number[]; count: number; integrated?: boolean };
  integration?: boolean;
  fanout?: number;
  fanout_of?: number;
  fanout_index?: number;
  fanout_selected?: boolean;
  fanout_redirect?: number;
  fanout_state?: { n: number; ids: number[]; requested: number; limited_by?: string;
    decided?: { winner: number | null; reason: string; dropped?: number[] } };
  dropped_reason?: string;
  handoff_from?: number;
  handed_off_to?: number[];
}

export type LeaderTier = "explore" | "implement" | "review" | "hard" | "prove";
export interface PlanItem {
  id: string; title: string; tier: LeaderTier; depends_on: string[]; files: string[]; checks: CheckSpec[];
  status: "planned" | "delegated" | "done" | "integrated"; task_id: number | null; removed?: boolean;
}
export interface TimelineRow { at: number; kind: string; text: string }
export interface LeaderQuestion { id: string; question: string; options: string[]; asked_at: number; answer: string | null; answered_at: number | null }
export interface TeamResult {
  summary: string; outcome: "done" | "blocked"; finished_at: number; remaining: string[];
  checks: { status: "passed" | "failed" | "error"; ran_at: number; commands: string[] } | null;
  changes: { files: string[]; count: number; added: number; removed: number } | null;
  usage: { input_tokens: number; output_tokens: number; cost_usd: number };
  can_land: boolean; landed: boolean; team_branch: string; base_branch: string;
  /** 変更ファイルを読めなかった理由・片付けずに残した作業フォルダ（どちらも、あるときだけ） */
  changes_error?: string; kept?: string[];
  /** 片付けた作業フォルダと一緒に消えた、.gitignore に当たるファイルの知らせ */
  cleared_notes?: string[];
}
export interface McpLogRow { at: number; tool: string; ok: boolean; seconds: number }

/** チームに添える資料。path だけを持ち、中身はチームリーダーが必要なときに読む。 */
export interface TeamInput { path: string; source?: string; label?: string }

/** 管制室の要対応 1 件（人を待っている物）。 */
export type RoomAttention =
  | { kind: "question"; id: string; text: string; options: string[]; at: number }
  | { kind: "stopped"; status: string; text: string }
  | { kind: "stuck"; task: number; text: string; reason: "no_handoff" | "blocked" }
  | { kind: "land"; text: string; changes: number; checks: string | null }
  | { kind: "draft"; conversation_id: string };
/** 管制室の 1 行（要約 API の room）。状態は attention（人を待っている）・running・done・idle。 */
export interface TeamRoom {
  state: "attention" | "running" | "done" | "idle";
  attention: RoomAttention[];
  phase: "" | "plan" | "explore" | "implement" | "review";
  progress: { done: number; total: number };
  active: number;
  leader_status: string;
  outcome: string;
  landed: boolean;
  request: string;
  started_at: number;
  finished_at: number;
  tokens: number;
  cost_usd: number;
  /** 作った会話（無ければ空）。会話のカードが自分の会話のチームだけを選ぶのに使う。 */
  conversation_id: string;
  /** 一番新しい動きの 1 行（進行の行だけ・担い手の報告は入らない）。 */
  last: string;
  /** 結果の要約（終わったチーム）。 */
  summary: string;
  can_land: boolean;
  /** 依頼書の下書きの本文（下書きのときだけ。無ければ空）。 */
  draft: string;
  /** 任せたのに始められず下書きへ戻った理由と、任せようとした機械。 */
  draft_error?: string;
  draft_machine?: string;
  local_only?: boolean;
}

/** チームを動かせる機械（docs/remote-teams.md）。closed_reason は手元の LLM だけのチームのとき。 */
interface MachineState { ready: boolean; reason: string; closed_reason: string }
export interface TeamMachines {
  /** 設定で決めた機械（空はこの機械）。 */
  default: string;
  here: MachineState;
  machines: (MachineState & { id: string; name: string; asleep: boolean; busy: boolean })[];
  /** 最初に選んでおく機械（空はこの機械）。 */
  recommended: string;
  /** この機械の会話で OpenCode が動くか。動かなければ、依頼書の下書きは会話の LLM が作る。 */
  opencode: boolean;
  /** 許可を頼んで、相手の返事を待っている機械がある。 */
  waiting?: boolean;
}
export const TEAM_MACHINES_KEY = ["commander-team-machines"] as const;
export async function fetchTeamMachines(): Promise<TeamMachines> {
  return api<TeamMachines>("/commander/team-machines");
}
export async function putTeamMachine(machine: string): Promise<void> {
  await api("/commander/settings/team-machine", { method: "PUT", json: { machine } });
}
/** ほかの機械で動いているチームの様子。step が running になるまでは said（と送った量）を見せる。 */
export interface RemoteTeam {
  machine: string; name: string; step: string; said?: string; done?: number | null; total?: number | null;
  uncommitted: boolean; left_out: string[]; problem: string; seen: number; closed: boolean; lost: string;
  /** 止めると決めたが、相手が休んでいてまだ伝わっていない（次に起きた時に止まる） */
  stopping?: boolean;
}

export interface Team {
  id: string;
  name: string;
  created_at: number;
  /** このチームだけ変えた設定の名前（無い項目は全体の既定どおり）。 */
  overrides?: string[];
  /** 要約（?summary=true）のときだけ付く。 */
  room?: TeamRoom;
  /** 動かしている機械（この機械なら無い）。 */
  machine?: string;
  remote?: RemoteTeam | null;
  members: TeamMember[];
  tasks: TeamTask[];
  /** 見張りの通知（既定オン）。 */
  notify?: boolean;
  /** チームの前提。送り込みの文面の先頭に付く。 */
  brief?: string;
  /** 資料（/data1tb・/data2tb のファイル・フォルダ）。チームリーダーにはパスの一覧だけを渡す。 */
  inputs?: TeamInput[];
  /** 閉じたチーム（ローカル LLM 以外の担い手・外部のモデル・Web の調査を断る）。既定は切。 */
  local_only?: boolean;
  /** 資料の区分（public・open・dev。空＝分からない。RunPod の担い手は区分が決まったチームだけ）。 */
  data_class?: string;
  /** RunPod の API サーバーの設定（形・GPU・止めるまでの分・使う時間の見込み・チームの上限）。 */
  runpod?: TeamRunpodConfig;
  /** スウォーム（担い手の自動の増減・仕事の分割・fanout・受け渡し）。既定は切。 */
  swarm?: boolean;
  swarm_max?: number;
  swarm_day_tokens?: number;
  swarm_task_tokens?: number;
  swarm_view?: { nodes: { node_id: string; trust: string; kind: string; slots_total: number; slots_busy: number; free: number; healthy: boolean; provider?: string }[];
    day_tokens: number; spawned: number; reaped: number; active: number; last?: { at: number; text: string } | null } | null;
  /** AONEXIS の起動のとき、再起動で中断されたチームリーダーを自動で再開する（既定は入）。 */
  auto_resume?: boolean;
  /** 送る前に担当の会話をリセットする（既定 true）。 */
  reset_before_dispatch?: boolean;
  /** 上限で止まったとき: handoff（別の担い手へ引き継ぐ・既定）／wait（回復を待つ）。 */
  on_limit?: OnLimit;
  /** 担い手の候補の順番（メンバーの key）。空なら既定の順。 */
  fallback?: string[];
  max_parallel?: number;
  local_parallel?: number;
  auto_run?: boolean;
  /** チームの作業場所（CodeDEV の team-日時）。 */
  workdir?: string;
  workdir_folder?: string;
  workdir_name?: string;
  parallel?: { running: number; max: number; waiting: number; local_max: number };
  roles?: TeamRoleDef[];
  /** 任命されたチームリーダー。無ければ既定のチームリーダー（leader_effective）。 */
  leader?: Endpoint | null;
  leader_effective?: Endpoint;
  /** 設定のリーダーが使えず別の CLI に替えたときの理由（無ければ空）。 */
  leader_notice?: string;
  leader_run?: {
    status: "running" | "done" | "failed" | "blocked" | "stopped"; started_at?: number; endpoint?: string; tasks?: number; reason?: string;
    dropped?: string[]; goal?: string; resumes?: number; n?: number;
    finish?: { summary: string; outcome: "done" | "blocked"; at?: number } | null;
    model_label?: string;
    /** 設定のリーダー（OpenCode）を替えて動かした理由 */
    notice?: string;
  };
  created_by?: string;
  /** T3c */
  plan?: { markdown: string; items: PlanItem[]; updated_at: number };
  timeline?: TimelineRow[];
  questions?: LeaderQuestion[];
  requests?: { at: number; text: string }[];
  result?: TeamResult;
  mcp_log?: McpLogRow[];
  leader_runs?: { status: string; endpoint: string; seconds?: number; reason?: string; ended_at?: number }[];
  usage_total?: { input_tokens: number; output_tokens: number; cost_usd: number };
  git?: { enabled?: boolean; origin_was_git?: boolean; base_branch?: string; team_branch?: string; reason?: string };
  /** 会話から作った依頼書の下書き（CT1）。利用者が「この内容で任せる」を押すまで走らない。 */
  draft?: { text: string; at: number } | null;
  /** 作った会話（CT1）。会話の画面のカードと、チームの画面の「会話を開く」に使う。 */
  origin?: { conversation_id?: string };
  autonomy?: "high" | "ask";
  /** OpenCode の担い手の箱の関所（このチームだけ）。default = 全体の設定に従う */
  opencode_egress?: "default" | "on" | "off";
  web_research?: boolean;
  git_init?: boolean;
}

export interface TaskFields {
  title?: string;
  goal?: string;
  acceptance?: string;
  files?: string[];
  checks?: CheckSpec[];
  assignee?: string;
  status?: TaskStatus;
  role?: string;
}

const teamUrl = (id: string) => `/commander/teams/${encodeURIComponent(id)}`;
const taskUrl = (id: string, task: number) => `${teamUrl(id)}/tasks/${task}`;

export async function fetchTeams(): Promise<Team[]> {
  return (await api<{ teams: Team[] }>("/commander/teams")).teams;
}
/** 一覧の要約（id・名前・各タスクの担当と止まった理由だけ）。携帯の定期の取り直し用で、全文は 240KB を超える。 */
export async function fetchTeamsSummary(): Promise<Team[]> {
  return (await api<{ teams: Team[] }>("/commander/teams?summary=true")).teams;
}
/** ナビの印: 人を待っているチームの数（軽い口。tmux を見ない）。 */
export interface TeamsAttention { teams: number; items: { team_id: string; name: string; kind: string; count: number; conversation_id?: string }[] }
export async function fetchTeamsAttention(): Promise<TeamsAttention> {
  return api("/commander/teams/attention");
}
/** 止まった・直したい仕事を、指示つきでもう一度やらせる（AI アシスタントの nexarch_team_task redo と同じ処理）。 */
export async function redoTask(id: string, task: number, note: string): Promise<void> {
  await api(`${taskUrl(id, task)}/redo`, { method: "POST", json: { note } });
}
/** 仕事を取り下げる（nexarch_team_task drop と同じ処理）。 */
export async function dropTask(id: string, task: number, reason = ""): Promise<void> {
  await api(`${taskUrl(id, task)}/drop`, { method: "POST", json: { reason } });
}
export async function createTeam(name: string): Promise<Team> {
  return api<Team>("/commander/teams", { method: "POST", json: { name } });
}
/** 目標からチームを作る（チームリーダーが計画する。結果は一覧の leader_run で見る）。workdir が空なら新しい自動の作業場所。 */
export async function createAutoTeam(goal: string, workdir = "", name = "", inputPaths: string[] = [], machine = ""): Promise<Team> {
  return api<Team>("/commander/teams/auto", { method: "POST", json: { goal, workdir, name, ...(inputPaths.length ? { input_paths: inputPaths } : {}), ...(machine ? { machine } : {}) } });
}
/** 既存のチームのチームリーダーに一文を頼む（計画を作って板へ足す。結果は一覧の leader_run で見る）。 */
export async function askLeader(id: string, goal: string, inputPaths: string[] = []): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/leader/run`, { method: "POST", json: { goal, ...(inputPaths.length ? { input_paths: inputPaths } : {}) } });
}
export async function answerLeaderQuestion(id: string, questionId: string, answer: string): Promise<void> {
  await api(`${teamUrl(id)}/questions/${encodeURIComponent(questionId)}/answer`, { method: "POST", json: { answer } });
}
export async function resumeLeader(id: string): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/leader/resume`, { method: "POST" });
}
/** 会話から作った依頼書の下書きを始める（直した文があればそれで）。machine は動かす機械（空はこの機械）。 */
export async function startTeamDraft(id: string, text = "", machine = ""): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/draft/start`, { method: "POST", json: { text, ...(machine ? { machine } : {}) } });
}
/** 依頼書の下書きのまま、やめる（走っていないチームを消す）。 */
export async function discardTeamDraft(id: string): Promise<void> {
  await api(`${teamUrl(id)}/draft`, { method: "DELETE" });
}
/** 走っているチームリーダーへ伝える（指示・レビューの指摘）。team_status・wait の new_notes で届く。 */
export async function noteLeader(id: string, text: string): Promise<void> {
  await api(`${teamUrl(id)}/leader/note`, { method: "POST", json: { text } });
}
/** 止める。答えは、すぐには止まらない時の知らせ（相手の機械が休んでいる）。すぐ止まれば空。 */
export async function stopLeader(id: string): Promise<string> {
  return (await api<{ stopped: boolean; note?: string }>(`${teamUrl(id)}/leader/stop`, { method: "POST" })).note ?? "";
}
/** 「取り込む」: チームのブランチを元のブランチへ（元から git の作業場所だけ）。 */
export async function landTeam(id: string): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/leader/land`, { method: "POST" });
}
export async function setTeamRoles(id: string, roles: TeamRoleDef[]): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/roles`, { method: "PUT", json: { roles } });
}
export async function setTeamLeader(id: string, leader: Endpoint | null): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/leader`, { method: "PUT", json: { leader } });
}
/** 引き継ぎ先が無くて止まったタスクへ、選んだ担い手で引き継いで再開する。 */
export async function chooseHandoff(id: string, task: number, endpoint: Endpoint, addToSecondary: boolean): Promise<TeamTask> {
  return api<TeamTask>(`${teamUrl(id)}/tasks/${task}/handoff`, { method: "POST", json: { endpoint, add_to_secondary: addToSecondary } });
}
export async function updateTeam(
  id: string,
  fields: {
    name?: string; brief?: string; reset_before_dispatch?: boolean; on_limit?: OnLimit; fallback?: string[];
    max_parallel?: number; local_parallel?: number; auto_run?: boolean;
    autonomy?: "high" | "ask"; web_research?: boolean; git_init?: boolean; opencode_egress?: "default" | "on" | "off";
    local_only?: boolean; auto_resume?: boolean;
    data_class?: string; runpod?: Partial<TeamRunpodConfig>;
    swarm?: boolean; swarm_max?: number; swarm_day_tokens?: number; swarm_task_tokens?: number;
    /** 既定へ戻す項目（「このチームだけ」をやめ、今の全体の既定の値にする）。 */
    reset?: string[];
  },
): Promise<Team> {
  return api<Team>(teamUrl(id), { method: "PUT", json: fields });
}
export async function setTeamNotify(id: string, notify: boolean): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/notify`, { method: "PUT", json: { notify } });
}
/** 片付ける: チームを「完了」にして閉じる（走っている物を止め、残った待ち・止まった仕事を取り下げる）。 */
export async function closeTeam(id: string, summary = ""): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/close`, { method: "POST", json: { summary } });
}
export interface TeamCleared { kept?: string[]; notes?: string[] }
/** 消す。戻るのは、失う物があるため残した作業フォルダ・ブランチと理由（kept）、一緒に消えた .gitignore のファイルの知らせ（notes）。 */
export const deleteTeam = (id: string) => api<TeamCleared>(teamUrl(id), { method: "DELETE" });
/** 片付けの知らせ（何も無ければ done のまま）。 */
export const clearedText = (done: string, { kept = [], notes = [] }: TeamCleared) =>
  [done, ...(kept.length ? [`次の物は残しました: ${kept.join(" / ")}`] : []), ...notes].join("。");
export async function setTeamMembers(id: string, members: TeamMember[]): Promise<Team> {
  return api<Team>(`${teamUrl(id)}/members`, { method: "PUT", json: { members } });
}
export async function createTask(id: string, fields: TaskFields): Promise<TeamTask> {
  return api<TeamTask>(`${teamUrl(id)}/tasks`, { method: "POST", json: fields });
}
export async function updateTask(id: string, task: number, fields: TaskFields): Promise<TeamTask> {
  return api<TeamTask>(taskUrl(id, task), { method: "PUT", json: fields });
}
export async function deleteTask(id: string, task: number): Promise<void> {
  await api(taskUrl(id, task), { method: "DELETE" });
}
export async function dispatchTask(id: string, task: number): Promise<TeamTask> {
  return api<TeamTask>(`${taskUrl(id, task)}/dispatch`, { method: "POST" });
}
export async function stopTask(id: string, task: number): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`${taskUrl(id, task)}/stop`, { method: "POST" });
}
export async function collectTask(id: string, task: number): Promise<TeamTask> {
  return api<TeamTask>(`${taskUrl(id, task)}/collect`, { method: "POST" });
}
export async function putTaskReport(id: string, task: number, report: TaskReport): Promise<TeamTask> {
  return api<TeamTask>(`${taskUrl(id, task)}/report`, { method: "PUT", json: report });
}
