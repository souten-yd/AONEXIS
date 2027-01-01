/** AssistantChat の外の補助（型・保存・アップロード）。発言の部品（ChatMessage）と本体の両方から使う。 */
import { webUrl, type Machine } from "../../api/machine";
import type { CiteSource } from "../knowledge/citations";
import type { AssistantMode as Mode } from "./assistantMode";
import type { CodeChange } from "./OpenCodeChanges";
import type { OpenCodeTodo } from "./TodoFloat";
import type { OpenCodePermission, OpenCodeTool, PermissionMode } from "./OpenCodeActivity";

/** 添付した画像を返す URL（送った発言の中に出す）。 */
export const attachmentUrl = (machine: Machine, convId: string, id: string) =>
  machine.url(`/chat/conversations/${encodeURIComponent(convId)}/attachments/${encodeURIComponent(id)}`);

export interface SourceItem { reference_id?: string; title: string; url: string; snippet?: string; excerpt?: string; excerpt_preview?: string; source?: string; kind?: string; protected_doc?: boolean }

export function knowledgeReplySources(items: unknown): SourceItem[] {
  if (!Array.isArray(items)) return [];
  const valid = items.filter((s): s is SourceItem => s && typeof s === "object"
    && s.source === "Knowledge" && s.kind === "document" && typeof s.title === "string"
    && typeof s.reference_id === "string" && /^D[1-9][0-9]{0,2}$/.test(s.reference_id));
  const counts = new Map<string, number>();
  for (const s of valid) counts.set(s.reference_id!, (counts.get(s.reference_id!) ?? 0) + 1);
  return valid.filter(s => counts.get(s.reference_id!) === 1).map(s => ({
    reference_id: s.reference_id, title: s.title, url: "", kind: "document", source: "Knowledge",
    excerpt: typeof s.excerpt === "string" ? s.excerpt : undefined, protected_doc: s.protected_doc === true,
  }));
}

/** 参照文献 → 出典の印の小窓の出典（本文の [R12] から引く）。 */
export function sourcesToCite(sources: SourceItem[] | undefined): CiteSource[] {
  return (sources ?? []).map((s, i) => ({ s, n: i + 1 })).filter(({ s }) => s.reference_id).map(({ s, n }): CiteSource => {
    const url = webUrl(s.url);
    const kind: CiteSource["kind"] = s.kind === "paper" ? "paper" : /patents\.google|j-platpat|patentscope|freepatents/i.test(url) ? "patent"
      : /standard|iso\.org|jisc\.go\.jp|iec\.ch/i.test(url) ? "standard" : s.kind === "news" ? "news" : url ? "web" : "doc";
    return { id: s.reference_id!, n, title: s.title, kind, url: url || undefined, numericIndex: !/^D[1-9][0-9]{0,2}$/.test(s.reference_id!),
      protectedDoc: s.protected_doc, excerpt: s.excerpt || s.excerpt_preview || s.snippet || undefined };
  });
}
export interface Quality { score: number; label: string; breakdown: Record<string, number>; errors: string[]; warnings: string[] }
export interface GenData { name: string; definition: { nodes: { id: string; type: string; name?: string }[]; edges: unknown[] }; valid: boolean; warnings: string[]; goal: string; quality?: Quality }
export interface BuildState { lines: string[]; status: string; workflowId?: number; done: boolean; quality?: Quality }
export interface ResearchStep { tool: "web" | "academic"; query: string }
export interface AssistantPlan { mode: "chat" | "web" | "academic" | "deep" | "research"; reason: string; steps: ResearchStep[]; max_iterations: number; decided_by: "rule" | "llm" | "fallback" | "tools" }
export interface ResearchProgress { phase: string; label: string; iteration: number; details?: Record<string, unknown> }
export interface DeepResearchResult {
  rounds: number;
  search_calls: number;
  sources_discovered: number;
  sources_selected: number;
  repositories_inspected: number;
  coverage?: { coverage_score?: number; failed?: boolean; gaps?: string[]; contradictions?: string[] };
  citation_metrics?: { citation_coverage?: number; cited_sources?: number; report_chars?: number; revised?: boolean; section_count?: number; completed_sections?: number; missing_sections?: { title: string; reason: string }[] };
  coverage_limits?: string[];
  evidence_stages?: unknown;
  stage_log?: { phase: string; t: number }[];
  elapsed_s?: number;
  stop?: { reason?: string };
  verification?: { citation_stage?: { claims?: import("./ClaimEvidence").ClaimRow[] } | null } | null;
  context_profile?: { enabled?: boolean; requested_tokens?: number; applied?: boolean; runtime?: string; reason?: string };
}

/** Deep Research の「調査の形」（サーバーの research_view が作る。発言の meta.shape）。 */
export interface ShapeCite { ref: string; host: string; url: string }
export type ShapeValue = { value: string; unit: string; as_of: string; quote: string } & ShapeCite;
/** note は値の無い理由。more は、条件の違うほかの値（前の版の記録には無い）。 */
export type ShapeCell = { unknown: true; note?: string } | (ShapeValue & { unknown?: false; more?: ShapeValue[] });
export interface ShapeComparison {
  attributes: { name: string; unit: string; compare: string }[];
  rows: { name: string; cells: Record<string, ShapeCell> }[];
  unknown: number; total: number;
}
export interface ShapeGraph {
  root: string;
  nodes: { name: string; level: number; parent: string; why: string;
    link: ({ relation: string; label: string; sentence: string; explanation: string; supported: boolean; quote: string } & ShapeCite) | null;
    facts: ({ kind: string; label: string; text: string; quote: string } & ShapeCite)[] }[];
}
/** 使った深さと形・勧める形。前の版の記録は、代わりに調べ方（style・reason）を持つ（ResearchShape.tsx が読み替える）。 */
export interface ShapeChoice { level?: string; shape?: string; suggested?: string; detail?: string; style?: string; reason?: string }
export interface ResearchShape extends ShapeChoice {
  /** 「次に掘る所」の問い。古い記録・手元だけの調べには無い。 */
  next?: string[];
  query: string; assumptions: string[]; comparison: ShapeComparison | null; graph: ShapeGraph | null; skipped?: { compare?: string; dig?: string };
}
/** 計画の確認（dr_plan_confirm）で止まった回の記録（発言の meta.deep_plan）。 */
export interface DeepPlanCard { status: string; query: string; plan?: { shape?: string; intent?: { assumptions?: string[]; questions?: string[] } }; style?: ShapeChoice }

/** 届いた順の並び。t = 思考（thinking の from〜to 文字）、x = 本文（content の from〜to）、u = 道具（id） */
export type TimelineSeg = { k: "t" | "x"; from: number; to: number } | { k: "u"; id: string } | { k: "n"; id?: string; text: string };

/** 思考・本文の断片を並びの最後へ足す（同じ種類が続けば伸ばす）。 */
export function extendTimeline(timeline: TimelineSeg[] | undefined, k: "t" | "x", start: number, length: number): TimelineSeg[] {
  const list = timeline ?? [];
  const last = list[list.length - 1];
  if (last && last.k === k) return [...list.slice(0, -1), { ...last, to: start + length }];
  return [...list, { k, from: start, to: start + length }];
}

export interface PersistMsg {
  id: string;
  role: "user" | "assistant";
  content: string;
  thinking: string;
  status: string;
  job_id: string | null;
  model: string;
  /** 失敗・中断の理由（成功した回答では空）。 */
  error?: string;
  meta?: { auto_resume?: AutoResume; changes?: CodeChange[]; reverted?: boolean; resumed?: boolean; mode?: string; mode_choice?: string; model_choice?: string; code_model?: string; model_note?: string; research_depth?: string; research_papers?: boolean; agent_choice?: string; agent?: "build" | "plan"; project_path?: string; timeline?: TimelineSeg[]; auto_handoff?: { task: string }; handoff?: { messages: number; chars: number }; documents?: string[]; archives?: { id: string; name: string }[];
    imports?: { name: string; path: string; files: number }[]; sources?: SourceItem[]; knowledge_sources?: SourceItem[]; plan?: AssistantPlan; progress?: ResearchProgress[]; research?: DeepResearchResult; shape?: ResearchShape; deep_plan?: DeepPlanCard; compaction?: CompactionNote; attachments?: string[];
    tools?: OpenCodeTool[]; todos?: OpenCodeTodo[]; permissions?: OpenCodePermission[]; permission_mode?: PermissionMode; confidential?: boolean; auto_confidential?: string; protected_hidden?: number; checkpoint?: { sha: string; count: number; workspace: string };
    media?: ChatMedia;
    output_images?: { id: string; source: ReplyImageSource; reference_id?: string }[];
    answered?: Answered;
    memory?: { count: number; ids: number[] }; memory_created?: { created: number; pending: number } };
}

export type ReplyImageSource = "capture" | "web" | "mediaforge";
export type ReplyImage = { id: string; source: ReplyImageSource; url: string; referenceId?: string };

export function replyImages(machine: Machine, convId: string, messageId: string, items: unknown): ReplyImage[] | undefined {
  if (!Array.isArray(items) || !/^[0-9a-f]{16}$/.test(convId)) return undefined;
  return items.slice(0, 4).filter((item) => item && typeof item.id === "string" && /^[0-9a-f]{64}$/.test(item.id)
    && ["capture", "web", "mediaforge"].includes(item.source)).map((item) => ({
      id: item.id, source: item.source,
      referenceId: typeof item.reference_id === "string" && /^R[0-9A-Z]{1,12}$/.test(item.reference_id) ? item.reference_id : undefined,
      url: machine.url(`/chat/conversations/${convId}/messages/${encodeURIComponent(messageId)}/images/${item.id}`),
    }));
}

export interface ChatMedia { workspace: string; items: { path: string; kind: "image" | "video"; size: number }[] }

export interface Msg {
  role: "user" | "assistant";
  content: string;
  /** 送信直後、本文が届くまでだけ出す仮の文（「🔎 検索中...」）。本文（content）には入れない（読み上げ・コピー・保存の対象にしないため） */
  placeholder?: string;
  /** OpenCode がこの回で変えたファイル */
  changes?: CodeChange[];
  reverted?: boolean;
  /** 中断・止めた・失敗した OpenCode の回を「続きから」で再開し終えた（ボタンを二重に出さない） */
  resumed?: boolean;
  /** 再起動（更新）で中断した回の自動再開の印（resumed=再開した / needs_confirm=確認待ち / gave_up=上限で止めた） */
  autoResume?: AutoResume;
  /** 自動保存の時点（「この時点に戻す」の戻し先） */
  checkpoint?: { sha: string; count: number; workspace: string };
  /** この回に撮った画面・動画（作業場の画面の記録） */
  media?: ChatMedia;
  /** 送った画像（表示用の URL） */
  images?: string[];
  outputImages?: ReplyImage[];
  /** 送った圧縮ファイルの名前（OpenCode のプロジェクトへ展開した） */
  documents?: string[];
  archives?: string[];
  /** OpenCode: 道具の実行と許可の問い合わせ */
  tools?: OpenCodeTool[];
  todos?: OpenCodeTodo[];
  answered?: Answered;
  /** 回答した機能（"code" = OpenCode）。保存した発言から */
  answeredBy?: string;
  /** オフライン調査（外部へ調査しない）で答えた。外部の検索・取得はしていない */
  confidentialAnswer?: boolean;
  /** この回で会話に自動で鍵がかかった（守る資料を読んだ）。サーバーの知らせの文 */
  autoConfidential?: string;
  /** 鍵のない会話なので外した守る資料の件数（中身は届かない） */
  protectedHidden?: number;
  /** 答えに使った記憶（件数と ID。本文は持たない）と、この回で作った記憶 */
  memoryUsed?: { count: number; ids: number[] };
  memoryCreated?: { created: number; pending: number };
  /** OpenCode のエージェント（plan は計画だけ。何も変えない） */
  agent?: "build" | "plan";
  /** 自動の会話から、LLM の判断で OpenCode に任せた作業（2026-11-20 利用者「自動でも適切に OpenCode へ。すぐ移る」） */
  autoHandoff?: string;
  /** OpenCode: 届いた順の並び（思考・本文は文字の位置、道具は ID）。思考を道具の前後で分けて出す */
  timeline?: TimelineSeg[];
  /** OpenCode: この回答が動いたプロジェクト（解決したパス） */
  projectPath?: string;
  permissions?: OpenCodePermission[];
  /** 生成中のジョブ（停止に使う） */
  jobId?: string | null;
  kind?: "text" | "sources" | "gen" | "build" | "run";
  sources?: SourceItem[];
  knowledgeSources?: SourceItem[];
  gen?: GenData;
  build?: BuildState;
  thinking?: string;
  streaming?: boolean;
  // 永続チャット（DB 会話）: assistant メッセージの ID と状態
  messageId?: string;
  diagramReplyCompleted?: boolean; // authoritative terminal assistant DB state, not job status
  persistStatus?: string; // generating / completed / failed / interrupted / canceled
  /** 失敗・中断の理由（サーバーが記録したもの）。 */
  error?: string;
  connectionState?: "live" | "reconnecting";
  plan?: AssistantPlan;
  progress?: ResearchProgress[];
  research?: DeepResearchResult;
  /** Deep Research の調査の形（深さと形・前提・表・つながり）と、確認待ちの計画 */
  shape?: ResearchShape;
  deepPlan?: DeepPlanCard;
  /** この回答の前に古いやり取りを自動で要約した（会話の自動圧縮） */
  compaction?: CompactionNote;
}

/** 返事を作った機械とモデル（応答にある事実だけ）。away は別の機械、auto はモデルを「自動」で頼んだ回。 */
export interface Answered { machine: string; model: string; away: boolean; auto: boolean;
  /** 選んだ機械が使えず、この機械が代わりに答えた回だけ: そのことを伝える 1 行（サーバーの文） */ note?: string }

export interface CompactionNote { tokens_before?: number; tokens_after?: number; threshold?: number; folded_messages?: number }

/** 回答が最後まで出なかった終わり方。ジョブの状態（succeeded など）と発言の状態の両方を受ける。 */
export interface GenStats {
  phase: string; tokPerSec: number; genTokens: number;
  promptTokens: number | null; contextMax: number | null; detail?: string;
  /** コンテキストの使用量の分子（OpenCode だけ送る。直近 step の入力＋その後の生成）。
   *  無いとき（ふつうのチャット）は promptTokens + genTokens で計る。 */
  usedTokens?: number | null;
  /** 起きるのを待っている機械の id（待たずにこの機械で答えられる回だけ。「この機械で今すぐ答える」を出す） */
  waking?: string;
  /** waking があるときの、待っている返事の id（押した回の待ちだけを抜く） */
  turn?: string;
}

/** 再起動で中断した回の自動再開の印（サーバーの chat_resume.py が meta.auto_resume に書く） */
export type AutoResume = {
  state: "resumed" | "needs_confirm" | "gave_up";
  reason?: string;
  attempts?: number;
  manual?: boolean;
  how?: "continue" | "rerun";
};

export function settledStatus(status: unknown): string {
  if (status === "failed" || status === "canceled" || status === "interrupted") return status;
  if (status === "cancelled") return "canceled";
  return "completed";
}

/** DB の発言を画面の形へ。 */
export function restoreMessage(machine: Machine, convId: string, m: PersistMsg): Msg {
  return {
    role: m.role,
    content: m.content,
    images: m.meta?.attachments?.map((a) => attachmentUrl(machine, convId, a)),
    outputImages: m.role === "assistant" && m.status === "completed"
      ? replyImages(machine, convId, m.id, m.meta?.output_images) : undefined,
    documents: m.meta?.documents,
    archives: m.meta?.archives?.map((a) => a.name),
    tools: m.meta?.tools,
    todos: m.meta?.todos,
    changes: m.meta?.changes,
    reverted: m.meta?.reverted,
    resumed: m.meta?.resumed,
    autoResume: m.meta?.auto_resume,
    checkpoint: m.meta?.checkpoint,
    media: m.meta?.media,
    permissions: m.meta?.permissions,
    answeredBy: m.meta?.mode,
    answered: m.meta?.answered,
    confidentialAnswer: m.meta?.confidential,
    autoConfidential: m.meta?.auto_confidential || undefined,
    protectedHidden: m.meta?.protected_hidden || undefined,
    memoryUsed: m.meta?.memory,
    memoryCreated: m.meta?.memory_created,
    agent: m.meta?.agent,
    autoHandoff: m.meta?.auto_handoff?.task,
    timeline: m.meta?.timeline,
    projectPath: m.meta?.project_path,
    jobId: m.job_id,
    thinking: m.thinking || undefined,
    messageId: m.id,
    persistStatus: m.status,
    diagramReplyCompleted: m.role === "assistant" && m.status === "completed",
    error: m.error || undefined,
    streaming: m.status === "generating",
    sources: m.meta?.sources,
    knowledgeSources: m.role === "assistant" && m.status === "completed" ? knowledgeReplySources(m.meta?.knowledge_sources) : undefined,
    kind: m.meta?.sources?.length ? "sources" : "text",
    plan: m.meta?.plan,
    progress: m.meta?.progress,
    research: m.meta?.research,
    shape: m.role === "assistant" && m.status === "completed" && m.meta?.shape ? { ...m.meta.shape, assumptions: m.meta.shape.assumptions ?? [] } : undefined,
    deepPlan: m.meta?.deep_plan,
    compaction: m.meta?.compaction,
  };
}

export const LS_KEY = "cd-assistant-settings";
export const LS_HISTORY = "cd-assistant-history"; // PC の履歴の列を畳んだか（"min"）

export function readHistoryCollapsed(): boolean {
  try {
    return localStorage.getItem(LS_HISTORY) === "min";
  } catch {
    return false;
  }
}

/** 接続先とモデルの選択。機械ごとに別（手元の接続先を、相手の会話へ送らない）。 */
export function loadSettings(machine: Machine) {
  try {
    return JSON.parse(localStorage.getItem(machine.key(LS_KEY)) || "{}");
  } catch {
    return {};
  }
}

/** hint は空の会話に出す説明、short は機能メニューの一行、tile は＋メニューのタイルの短い名前（省略なし 2026-11-22）。 */
export const MODES: { id: Mode; icon: string; label: string; hint: string; short: string; tile?: string; needsEdit?: boolean }[] = [
  { id: "chat", icon: "💬", label: "Chat", short: "LLM と自由に対話", hint: "LLM と自由に対話します" },
  { id: "web", icon: "🌐", label: "Web Search", short: "Web を検索して根拠つきで回答", hint: "Web 検索（DuckDuckGo / SearXNG）の結果を根拠に回答します" },
  { id: "academic", icon: "🎓", label: "Academic", short: "論文・学術ソースを検索して回答", hint: "学術ソース串刺し検索（OpenAlex/arXiv 等）を根拠に回答します" },
  { id: "deep", icon: "🔬", label: "Deep Research", short: "分解して調べ、引用付きレポート（数分）", hint: "テーマを分解して収集し、引用付きレポートを生成します（数分かかります）" },
  { id: "research", icon: "🧭", label: "Research", short: "Web と学術を組み合わせた報告（数分）", hint: "Web と論文を集めて、引用付きの報告を作ります（数分かかります）" },
  { id: "gen", icon: "⚙️", label: "Generate Flow", tile: "Gen Flow", short: "ワークフローを自動で作って確認", hint: "やりたいことを書くと、ワークフローを自動生成 → 登録 → 動作確認 → 修正まで行います", needsEdit: true },
  { id: "run", icon: "▶", label: "Run Flow", short: "既存のワークフローを実行", hint: "既存のワークフローをチャットから実行し、結果を表示します" },
  { id: "code", icon: "⌨️", label: "OpenCode", short: "コーディングエージェントが作業", hint: "コーディングエージェント（OpenCode）がこのチャット内で作業し、進捗と結果を表示します（同じ会話で継続対話。フル操作はOpenCode画面から）" },
];
