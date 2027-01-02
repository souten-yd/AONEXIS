import { api } from "./client";
import type { LentThings } from "./addonLending";

export type NodeStatus = "asleep" | "waking" | "up" | "busy" | "down" | "cooldown" | "unknown" | "disabled" | "warming" | "blocked";
export type NodeTrust = "local" | "home_lan" | "external";

/** 推論ノード（登録した別の機械）。鍵の値は返ってこない（has_key だけ）。 */
export interface InferenceNode {
  id: string;
  name: string;
  base_url: string;
  kind: "linux" | "mac";
  trust: NodeTrust;
  /** 実際に扱う区分。手元の条件（鍵・暗号化した通信・利用者の明示）を満たさなければ external。 */
  effective_trust: NodeTrust;
  trust_reason: string;
  trust_confirmed_at?: string;
  trust_confirmed_by?: string;
  has_key: boolean;
  /** 証明書のピン留め（sha256）。自己署名の代理用。空なら CA の検証。 */
  tls_fingerprint?: string;
  tls_pinned?: boolean;
  tunnel?: string;
  secure_transport?: boolean;
  models: string[];
  slots: number;
  slots_total: number;
  slots_busy: number;
  on_demand: boolean;
  enabled: boolean;
  status: NodeStatus;
  /** 応答しない機械の見分け（言葉の表は features/machines/mood.ts）: resting = こちらが休ませた記録がある / silent = 記録が無い / unreachable = 起こしたが応答しない。応答していれば空。 */
  rest?: "" | "resting" | "silent" | "unreachable";
  rest_text?: string;
  /** 最後に応答した時刻（秒）。まだ 1 度も無ければ null。 */
  seen_at?: number | null;
  /** RunPod など外部の GPU を自動登録したノード（trust は external 固定）。 */
  provider?: string;
  block_reason?: string;
  busy_reason?: string;
  last_error?: string;
  last_checked?: number;
  latency_ms: number | null;
  p95_ms?: number | null;
  loaded?: string[] | null;
  /** モデルの取得中の進み具合（代理 0.7.0〜の /status の fetch。順番待ちも作業も無ければ null）。 */
  fetch?: NodeFetchStatus | null;
  /** 使いたいモデルをどのノードも持たないとき、共有から取らせてよいか（既定は取らない）。 */
  auto_fetch?: boolean;
  switching?: boolean;
  /** ノードの GPU（node-agent と AONEXIS の /node が同じ語で返す。計測が無い機械は各値が null・ノード自体が古いと null）。 */
  gpu?: NodeGpu | null;
  /** ノードの自己紹介（機械の名前・OS・版・役割）。口の無い古い代理は null。 */
  info?: { id?: string; name?: string; kind?: string; os?: string; version?: string; agent_version?: string; roles?: string[] } | null;
  /** モデルごとの詳細（種類・読み込み済みか・コンテキスト長・埋め込みの次元）。 */
  model_info?: NodeModelInfo[] | null;
  /** 電源の情報。wake=wol で Wake-on-LAN（broadcast 空 = ノードの /24）。auto_wake は寝ていたら振り分けから自動で起こす。この機械は can_suspend=false 固定。 */
  power: NodePower;
  /** 直近の Wake-on-LAN の結果（無ければ空のオブジェクト）。 */
  /** 代理が申告した電源の能力（true / false / "unknown"）。電源メニューの表示の判断に使う（false の操作は出さない）。古い代理・手で登録した機械は null。 */
  agent_power?: { can_suspend: boolean | "unknown"; can_poweroff: boolean | "unknown"; can_reboot: boolean | "unknown"; mem_sleep: string } | null;
  /** 6 桁でつないだとき自動で入れた項目の記録（値は持たない。MAC は power にある）。 */
  pair_auto?: { fields: string[]; wake: "none" | "wol" | "homehub"; wake_interface: string; wake_reason: string; wake_reason_text: string; network_reported: boolean } | null;
  /** 機械が知らせてきた、起こすときの MAC と送り先（reason_text は、起こせない理由。空なら起こせる。auto は、変わったら自動で直すか）。知らせてこない機械は null。 */
  wake_seen?: { interface: string; mac: string; broadcast: string; reason: string; sure: boolean; reason_text: string; auto: boolean } | null;
  /** つないだ直後の応答だけ: ハブがつながっていれば、機械の名前に似た電源つきの機器の id（無ければ空）。 */
  homehub_suggest?: string;
  /** 最後に起こした訳（ゲームをする機械を、要ると決めて起こした時の 1 文。無ければ空）。 */
  wake_why?: string;
  /** 機械ごとの「休んでいたら自動で起こす」は、いま入か（切り替えが見せる値。サーバーが、決まりと同じ物から出す）。 */
  wake_on?: boolean;
  wake_last?: { ok?: boolean; error?: string; waited_s?: number; at?: string };
  /** 代理（node-agent）の遠隔操作の状態。paired でなければ reason に理由。 */
  remote?: NodeRemote;
}

export interface NodeRemote {
  paired: boolean; reason: string; agent: boolean; agent_version: string; alerts: number;
  /** 代理が、この AONEXIS の鍵に付けた役割（primary・controller・user。手で登録した機械は空）。primary でなければ設定・モデル・電源・更新はできない。 */
  role?: string; client_id?: string; can_manage?: boolean; manage_reason?: string;
  /** 使われていないときの自動の停止を、いま待っている理由。 */
  idle_wait?: string[];
  /** 自動で休ませる見張りの今: この 24 時間に止めた回数と上限・いまの待ち（分。回数で延びる）・あと何分・止めない理由。見張っていない機械は無い。 */
  rest?: { count: number; limit: number; wait_min: number; left_min: number; reason: string } | null;
  /** 使用中かを知らせてくる機械（後ろに AONEXIS がいる）。そうでなければ、自動で電源を切る方は選べない。 */
  reports_use?: boolean;
  /** 代理の無い AONEXIS が、電源（眠らせる・切る）を任せてくれたか（docs/connect-machines.md）。貸し借りをしていない機械は null。 */
  lent_power?: boolean | null;
}

export interface NodeGpu {
  vendor?: string | null; name?: string | null; busy_percent?: number | null;
  vram_used_mb?: number | null; vram_total_mb?: number | null; vram_free_mb?: number | null; temperature_c?: number | null;
}

export interface NodeModelInfo {
  id: string; kind: "chat" | "embedding" | "rerank" | "asr" | "tts" | "vlm" | string; loaded: boolean;
  context_length?: number | null; embedding_dim?: number | null; runtime?: string;
}

export interface NodePower {
  /** none = 起こさない・wol = Wake-on-LAN・homehub = 家のハブ（QnapHomeHub）の SwitchBot が電源ボタンを押す（切った状態からも起こせる）。 */
  wake: "none" | "wol" | "homehub"; mac_address: string; broadcast: string; wake_port: number; wake_timeout_s: number; auto_wake: boolean;
  /** 「まかせ方」を選んだ後の、機械ごとの例外: 人が頼んだ仕事でも、自動では起こさない。 */
  keep_asleep?: boolean;
  can_suspend: boolean; idle_suspend_min: number;
  /** 使われていないとき: そのまま・眠らせる・電源を切る。古いサーバーは返さない（can_suspend だけ）。 */
  idle_action?: "none" | "suspend" | "poweroff";
  /** homehub のときのハブの機器の id。mac_address もあれば両方を試す（wake_order の順）。 */
  homehub_device?: string; wake_order?: "homehub_first" | "wol_first";
}

/** 家のハブ（QnapHomeHub）の機器。actions に power があれば、電源ボタンを押せる。 */
export interface HubDevice { id: string; name: string; deviceType: string; mode: string; controlProfile: string; actions: string[] }
/** 家のハブへの接続（鍵の値は返ってこない）。 */
export interface HubView { id: string; connected: boolean; base_url: string; has_key: boolean; devices: HubDevice[]; checked_at: string }

export interface InferenceNodesState {
  local: InferenceNode;
  nodes: InferenceNode[];
  settings: { chat_main_node: string };
  homehub?: HubView;
  decisions: { at: string; model: string; chosen?: string; skipped?: string; confidential?: boolean }[];
}

export interface NodeCreateBody {
  name: string;
  base_url: string;
  api_key: string;
  kind: "linux" | "mac";
  trust: "home_lan" | "external";
  trust_ack: boolean;
  on_demand: boolean;
  slots: number;
  tls_fingerprint?: string;
  power?: Partial<NodePower>;
}

export const nodesKey = ["inference-nodes"];
export const fetchNodes = () => api<InferenceNodesState>("/inference-nodes");
export const createNode = (json: NodeCreateBody) => api<InferenceNode>("/inference-nodes", { method: "POST", json });
export const patchNode = (id: string, json: Record<string, unknown>) =>
  api<InferenceNode>(`/inference-nodes/${encodeURIComponent(id)}`, { method: "PATCH", json });
export const deleteNode = (id: string) => api(`/inference-nodes/${encodeURIComponent(id)}`, { method: "DELETE" });
export const probeNode = (id: string) => api(`/inference-nodes/${encodeURIComponent(id)}/probe`, { method: "POST" });
export const setChatMain = (chat_main_node: string) =>
  api<{ chat_main_node: string }>("/inference-nodes/settings", { method: "PUT", json: { chat_main_node } });
export const connectHub = (base_url: string, api_key: string) => api<HubView>("/inference-nodes/homehub", { method: "PUT", json: { base_url, api_key } });
export const refreshHub = () => api<HubView>("/inference-nodes/homehub/refresh", { method: "POST" });
export const disconnectHub = () => api<HubView>("/inference-nodes/homehub", { method: "DELETE" });
export const wakeNode = (id: string) => api<InferenceNode>(`/inference-nodes/${encodeURIComponent(id)}/wake`, { method: "POST" });

// ---- 代理（node-agent）の遠隔操作（2026-12-19）。すべて settings.manage。鍵の値は扱わない。 ----
const nid = (id: string) => encodeURIComponent(id);

export type PowerAction = "suspend" | "poweroff" | "reboot";
/** 電源の操作の失敗。code は X-Node-Op-Code（gaming・streaming・inference_running・not_paired・bad_key・tls_mismatch など）。 */
export class NodeOpError extends Error {
  status: number; code: string;
  constructor(status: number, message: string, code: string) { super(message); this.status = status; this.code = code; }
}
export async function powerNode(id: string, action: PowerAction, force = false): Promise<void> {
  const res = await fetch(`/api/v1/inference-nodes/${nid(id)}/power`, {
    method: "POST", credentials: "same-origin",
    headers: { "X-Requested-With": "ControlDeck", "Content-Type": "application/json" },
    body: JSON.stringify({ action, force }),
  });
  if (res.ok) return;
  let detail = `エラー (${res.status})`;
  try { const b = await res.json(); if (typeof b.detail === "string") detail = b.detail; } catch { /* JSON でない */ }
  throw new NodeOpError(res.status, detail, res.headers.get("X-Node-Op-Code") ?? "");
}

export interface NodeDiag {
  schema?: string; version?: string; current?: string; previous?: string; lkg?: string; bad_versions?: string[];
  restarts?: { starts_24h?: number; crashes_24h?: number; child?: unknown[]; recent?: unknown[] };
  child?: { state?: string; pid?: number; loaded?: string[]; available?: string[]; slots?: number; last_error?: string };
  gpu?: { vendor?: string; busy_percent?: number | null; vram_used_mb?: number | null; vram_total_mb?: number | null; temp_c?: number | null };
  disk?: { path: string; free_gb: number; total_gb: number }[];
  memory?: { available_mb?: number; total_mb?: number; core_rss_kb?: number; ops_rss_kb?: number; unit?: { current?: number; high?: number; max?: number } };
  parts?: { name: string; pid?: number; rss_kb?: number; always?: boolean; model?: string }[];
  gaming?: boolean; busy?: boolean; reason?: string; game?: { app_id?: string; name?: string | null; source?: string } | null;
  errors?: { last_error?: string; recent?: { kind: string; at?: string | number; [k: string]: unknown }[]; update?: unknown };
  clock?: { time?: number; ntp_synced?: boolean | null };
  cert?: { not_after?: string };
  warnings?: string[]; ops?: unknown[];
}
export interface NodeAlert { at: string; kind: string; text: string; detail?: unknown }
export interface NodeDiagResponse { diag: NodeDiag; alerts: NodeAlert[] }
export type NodeLogSource = "agent" | "server" | "audit" | "events" | "starts";
export interface NodeAgentModel {
  id: string; file?: string; size_mb?: number; quant?: string; ctx?: number; parallel?: number; ngl?: number; loaded: boolean; source?: string; fits_vram?: boolean;
}
export interface NodeAgentModels { models: NodeAgentModel[]; disk?: { free_gb: number; total_gb: number }; vram_total_mb?: number }
export interface NodeModelBody { alias?: string; model?: string; file?: string; ctx?: number; parallel?: number; ngl?: number; delete_file?: boolean }

export const nodeDiagKey = (id: string) => ["inference-nodes", id, "diag"];
export const nodeLogsKey = (id: string, source: string, lines: number) => ["inference-nodes", id, "logs", source, lines];
export const nodeModelsKey = (id: string) => ["inference-nodes", id, "models"];
export const fetchNodeDiag = (id: string) => api<NodeDiagResponse>(`/inference-nodes/${nid(id)}/agent/diag`);
export const fetchNodeLogs = (id: string, source: NodeLogSource, lines = 200) =>
  api<{ source: string; lines: string[] }>(`/inference-nodes/${nid(id)}/agent/logs?source=${source}&lines=${lines}`);
export const updateNodeAgent = (id: string, json: { version?: string; dev?: boolean; allow_bad?: boolean }) =>
  api<{ accepted: boolean; version: string; sent_version: string }>(`/inference-nodes/${nid(id)}/agent/update`, { method: "POST", json });
export const rollbackNodeAgent = (id: string) => api(`/inference-nodes/${nid(id)}/agent/rollback`, { method: "POST" });
export const fetchNodeModels = (id: string) => api<NodeAgentModels>(`/inference-nodes/${nid(id)}/agent/models`);
export const nodeModelOp = (id: string, op: "add" | "remove" | "load" | "unload", json: NodeModelBody) =>
  api(`/inference-nodes/${nid(id)}/agent/models/${op}`, { method: "POST", json });

// ---- モデルの取得と保存（ControlDeckNode 0.7.0。推論 PC の model-share から取る）----
export interface NodeFetchStatus {
  queued: number; running: boolean; state?: string | null; target?: string | null; bytes_done?: number | null; bytes_total?: number | null;
  speed_bps?: number | null; eta_s?: number | null; paused_reason?: string | null; message?: string | null;
}
export interface NodeCacheItem {
  id: string; name: string; size: number; origin: "share" | "manual"; pinned: boolean; fetched_at?: number | null; last_used_at?: number | null;
  loaded: boolean; verified?: boolean | null; files: number; source: string; in_use?: boolean;
}
export interface NodeCacheSettings {
  share_url: string; max_gb: number; reserve_gb: number; auto_evict: boolean; fetch_while_gaming: boolean; gaming_limit_mbps: number; limit_mbps: number;
  infer_policy?: "wait" | "throttle"; infer_limit_mbps?: number;
}
export interface NodeCacheState {
  settings: NodeCacheSettings; limit_bytes: number; limit_source: "auto" | "manual"; managed_bytes: number;
  disk: { free_bytes: number; total_bytes: number } | null; items: NodeCacheItem[];
  queue: { id: string; root: string; paths?: string[] | null; dir?: string | null }[];
  job: { state?: string; bytes_done?: number; bytes_total?: number; target?: string; message?: string; paused_reason?: string; error?: { code: string; message: string } };
  history: { result: string; model?: string; message?: string; verified?: boolean }[];
  expected_share_url: string; problems: string[]; auto_fetch: boolean; can_manage: boolean;
}
export interface NodeShareUnit { kind: "gguf" | "folder" | "file"; root: string; model: string; label: string; size: number; paths?: string[]; dir?: string; files: number }
export const nodeCacheKey = (id: string) => ["inference-nodes", id, "cache"];
export const nodeCacheRemoteKey = (id: string) => ["inference-nodes", id, "cache-remote"];
export const fetchNodeCache = (id: string) => api<NodeCacheState>(`/inference-nodes/${nid(id)}/agent/cache`);
export const fetchNodeCacheRemote = (id: string) => api<{ share_url: string; units: NodeShareUnit[] }>(`/inference-nodes/${nid(id)}/agent/cache/remote`);
export const nodeCacheOp = (id: string, action: "settings" | "fetch" | "cancel" | "pin" | "remove", json: Record<string, unknown>) =>
  api(`/inference-nodes/${nid(id)}/agent/cache/${action}`, { method: "POST", json });
export const pushNodeShareUrl = (id: string) => api<{ ok: boolean; share_url: string; problems: string[] }>(`/inference-nodes/${nid(id)}/agent/cache/push-share-url`, { method: "POST" });

// ---- 6 桁でつなぐ（2026-12-19 約束 controldeck-node-pair/1）。新しい鍵は backend のメモリに保留で持ち、画面へは来ない。 ----
export interface PairFound {
  host: string; label: string; name: string; kind: string; profile: string; version: string; pairing_open: boolean; registered: boolean;
  /** 答えた相手: 代理（無ければこれ）か、AONEXIS そのもの（api/link.ts でつなぐ）。 */
  via?: "agent" | "aonexis";
  /** via が aonexis のとき: 代理でつながっているならその名前・もう登録してあるか（入れ直しになる）・それが「無効」か・いま、この機械を相手に使わせている物。 */
  registered_as?: string; relink?: boolean; off?: boolean; lent?: LentThings | null;
}
export interface PairDiscovery { found: PairFound[]; skipped: { host: string; reason: string }[]; tailscale: "ok" | "missing" | "error"; tried: number }
export interface PairStarted { pending_id: string; fingerprint: string; name: string; kind: string; profile: string; version: string; role: string; expires_in: number; network_reported?: boolean }
export const discoverPair = (hosts: string[]) => api<PairDiscovery>("/inference-nodes/pair/discover", { method: "POST", json: { hosts } });
/** 1 台の窓の状態を読み直す（開いたかを数秒おきに見る）。見つからなければ found は null。 */
export const infoPair = ({ host, via }: PairFound) => api<{ found: PairFound | null }>("/inference-nodes/pair/info", { method: "POST", json: { host, via } });
export const startPair = (host: string, code: string) => api<PairStarted>("/inference-nodes/pair/start", { method: "POST", json: { host, code } });
export const confirmPair = (pending_id: string, match: boolean) =>
  api<InferenceNode | { cancelled: true }>("/inference-nodes/pair/confirm", { method: "POST", json: { pending_id, match } });
