import { restoreResearchProgress } from "./ResearchProgressCard";
import { ChoicePicker, depthChoices, shapeChoices, validShape, type ResearchLevelId, type ResearchShapeId } from "./ResearchShape";
/** AI アシスタント — チャット / Web・学術検索 / Deep サーチ / ワークフロー生成・実行。
 *
 * - チャット: ローカル LLM（OpenAI 互換）とストリーミング対話
 * - Web検索/学術検索: 検索結果を根拠に回答（出典表示、SearXNG 対応）
 * - Deepサーチ: サブ質問分解→収集→引用付きレポート
 * - フロー生成: 目的→定義生成→登録→動作確認→自動修正（ビルドログ表示）
 * - フロー実行: 既存ワークフローをチャットから実行し signal.display を表示
 */
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ApiError, api as hereApi, wsUrl } from "../../api/client";
import { AWAY_MAX_BYTES, machineOf, useMachine } from "../../api/machine";
import { clientOf, shellClient } from "../../api/queryClient";
import { useMeta } from "../../api/hooks";
import { useAuth, useToasts } from "../../stores";
import { IconChip, IconConversation, IconFolder, IconLock, IconLockOpen, IconMic, IconSparkle, IconSearch, IconSend, IconSpeaker, IconStop, IconTerminal } from "../../components/icons";
import { IconCommander } from "../../navigation";
import { SHELL_TOPBAR_CLASS, ShellMenuButton, useShell } from "../../layouts/shell";
import { FilePicker } from "../../components/FilePicker";
import { MachineCopies, useMachineCopy } from "../desk/MachineCopy";
import { useMachineFile, type MachineFile } from "../desk/MachinePicker";
import { MakePlaceSelect, lastPlace, makePlaceBox, rememberPlace, useMakePlaces, type MakePlace } from "../machines/MakePlace";
import { detectAssistantMode, oldChoice, researchLevelOf, researchMode, resolveConversationPrefs, SEARCH_MODES, updateConversationPrefs, validChoice, wantsResearch, type AssistantMode as Mode, type AssistantModeChoice, type ConversationPrefs, type ResearchDepth } from "./assistantMode";
import { useAssistantAsr } from "./useAssistantAsr";
import { useAssistantTts } from "./useAssistantTts";
import { useWakeLock } from "../../hooks/useWakeLock";
import { useUxPrefs } from "../../stores/uxPrefs";
import { getSpeechEngines } from "../../api/speech";
import { DiffAskContext } from "./DiffAsk";
import { TodoFloat, type OpenCodeTodo } from "./TodoFloat";
import { QueuedRequests, VoiceWave, type QueuedItem } from "./QueuedRequests";
import { type CodeChange } from "./OpenCodeChanges";
import { type MessageAction } from "./MessageActions";
import { reportClientTiming } from "../../lib/clientTiming";
import { ConfirmDialog } from "../../components/ui";
import { ConversationLockContext, LockSheet, LockedStrip, VAULT_TITLE, rememberVaultSource, vaultSource } from "./ConversationLock";
import { RestoreDialog, restoreCode, type RestoreChoice } from "./RestoreDialog";
import { WS_NEW, WS_PREFIX, WorkspaceBar, selectedWorkspace, workspaceModelPill, workspaceValue, type DevWorkspace, type WorkspaceProgressItem } from "./DevWorkspace";
import { RunCommandContext, RunCommandSheet, type RunCommandRequest } from "./RunCommandSheet";
import { clearAskFromUrl, keepConversationInUrl, readAsk, readProject } from "./askParam";
import { AwayChats } from "./AwayChats";
import { readChats, useAllConversations, useProjectsElsewhere, type CodeProjects } from "./elsewhere";
import { MachineTag, stateLabel, WakeButton } from "../machines/MachineParts";
import { useMachineView } from "../machines/machines";
import { AssistantSide, AssistantWelcome } from "./AssistantDesk";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { LS_CONV, targetInfo, type CapabilityId, type DevTargetState } from "./workspaceTargets";
import { writeClipboard } from "../../lib/clipboard";
import {
  ConversationHistory, HistoryCloseButton, HistoryHeader, HistorySheet, IconHistoryPanel, TitleEditor,
  type ConversationSummary,
} from "./ConversationHistory";
import {
  LS_HISTORY, LS_KEY, MODES, attachmentUrl, extendTimeline, knowledgeReplySources, loadSettings, readHistoryCollapsed, replyImages, restoreMessage, settledStatus,
  type AssistantPlan, type BuildState, type GenData, type GenStats, type Msg, type PersistMsg,
} from "./chatState";
import { GenStatsBadge, MessageBubble, RoleModels, SpeakerToggle } from "./ChatMessage";
import { ModelPicker, ModelSelect, choiceName, defaultChoiceId, findChoice, ownMachine, useModelChoices } from "./ModelPicker";
import { UsbHint, useProjectUsb } from "./ProjectUsb";
import { agentIcon, ComposerPill, modeIcon, permissionIcon, PlusMenu, type PlusAction, type PlusToggle } from "./PlusMenu";
import { canRunTeams, useTeamMachines } from "../commander/TeamMachine";
import { ConversationTeams } from "./ConversationTeams";
import { WaitingTeams } from "./WaitingTeams";
import {
  PERMISSION_MODES, StopContext, mergeTool,
  type OpenCodePermission, type OpenCodeTool, type PermissionMode,
} from "./OpenCodeActivity";



/** 本文が無く画像だけを送るときの発言。 */
const DOCUMENT_ONLY_PROMPT = "添付した資料を確認してください。";
const IMAGE_ONLY_PROMPT = "添付した画像を見てください。";
const ARCHIVE_ONLY_PROMPT = "添付した圧縮ファイルの中身を確認して、構成と内容を説明してください。";
/** 圧縮ファイルの名前（サーバーの archive_import.SUFFIXES と同じ） */
const ARCHIVE_RE = /\.(zip|7z|rar|tar|tgz|tbz2|txz|tar\.gz|tar\.bz2|tar\.xz)$/i;
const ARCHIVE_MAX_BYTES = 200 * 1024 * 1024;
/** 作業場所の選択で、ほかの機械のプロジェクトを表す値（機械の id と名前。名前が空なら新規作成） */
const AWAY_PREFIX = "at:";
/** 作業フォルダの選択の「〇〇 へ写す」。 */
const COPY_PROJECT = "__copy__";

interface MemoryFlags { no_use: boolean; no_save: boolean }
const NO_MEMORY_FLAGS: MemoryFlags = { no_use: false, no_save: false };
const NEW_CHAT_TITLE = "新しいチャット";
/** 報告を作る調査（しっかり・とことん）の情報源 */
const RESEARCH_SOURCES = [
  ["web", "Web / PDF"], ["academic", "学術"], ["github", "GitHub"], ["direct", "直接URL"],
  ["knowledge", "一般のナレッジ"], ["local_code", "ローカルコード"], ["patent", "特許"], ["market", "市場"],
] as const;
const SOURCE_LABEL = "flex min-h-9 items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-2 text-xs dark:border-zinc-700 dark:bg-zinc-900";
const LS_TTS_REPLY = "cd-assistant-tts-reply"; // TTS 返答（回答を読み上げる）を端末ごとに覚える
/** 会話モードの段階。話し終わりは、最後の声から TALK_TURN_END_MS 黙ったとき */
type TalkPhase = "off" | "starting" | "listening" | "thinking" | "speaking";
const TALK_TURN_END_MS = 1200;
/** 会話モードの回答傾向（backend の voice_style.STYLES と同じ並び）。AI 設定で選び、端末に保存する。
 *  2026-11-19 利用者「会話モードの回答傾向を複数から選べるように。モデル選択のところで設定したい」 */
const LS_VOICE_STYLE = "cd-assistant-voice-style";
const VOICE_STYLES: [string, string][] = [
  ["friendly", "フレンドリー"], ["polite", "丁寧"], ["concise", "簡潔"], ["teacher", "英会話の先生"], ["listener", "聞き役"],
];
const voiceStyle = () => {
  try {
    const saved = localStorage.getItem(LS_VOICE_STYLE) || "";
    return VOICE_STYLES.some(([id]) => id === saved) ? saved : "friendly";
  } catch { return "friendly"; }
};


/** アプリの殻（AppLayout）の中に置く 1 画面。上の行は殻と同じ形で、左上の ☰ が
 *  同じドロワーを開く。画面は高さ固定で、動くのは会話の一覧だけ。 */
export default function AssistantChat() {
  const shell = useShell();
  const can = useAuth((s) => s.can);
  const show = useToasts((s) => s.show);
  const navigate = useNavigate();
  const qc = useQueryClient();
  // この会話を置く機械。機械が替わると、この部品ごと作り直される（MachineScope）ので、ここで受け取った宛先は最後まで変わらない
  const machine = useMachine();
  const { api, here } = machine;
  const { name: machineName, ready: machineReady, view: machineView } = useMachineView();

  const saved = useRef(loadSettings(machine)).current;
  const [storedChoice, setModeChoice] = useState<AssistantModeChoice>("auto");
  const [codeAgent, setCodeAgent] = useState<"build" | "plan">("build");
  // 「調査」の深さと、情報源を論文だけにするか（会話ごと）
  const [researchDepth, setResearchDepth] = useState<ResearchDepth>("auto");
  const [papers, setPapers] = useState(false);
  const [messages, setMessages] = useState<Msg[]>([]); // 会話本文は DB から復元
  const [askText] = useState(() => readAsk(window.location.search));      // ?ask=<問い>: 新しい会話の入力欄に置く（送らない）
  const [askProject] = useState(() => readProject(window.location.search));   // ?project=<名前>: そのプロジェクトで新しい会話を始める
  const carried = useLocation().state as { draft?: string; newName?: string } | null;     // 機械を替える前に書いていた文と、新しい名前
  const [input, setInput] = useState(askText || carried?.draft || "");
  // PC（1360px〜）の机（脇の文脈の列・新しい会話の姿）を出すか。狭い幅では DOM に置かない
  const deskWide = useMediaQuery("(min-width: 1360px)");
  const [busy, setBusy] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [talkStyle, setTalkStyle] = useState(voiceStyle);
  const chooseTalkStyle = (id: string) => {
    setTalkStyle(id);
    try { localStorage.setItem(LS_VOICE_STYLE, id); } catch { /* 保存できなくても今は使える */ }
  };
  const [baseUrl, setBaseUrl] = useState<string>(saved.baseUrl || "http://127.0.0.1:8765/api/v1/llm/v1");
  const [model, setModel] = useState<string>(saved.model || (here ? "" : "auto"));
  // 会話のモデルの選び方（ふつうのチャットも OpenCode も同じ札。ModelPicker.tsx）。
  // codeModel: OpenCode でだけ使うモデル（Zen など）。空なら会話のモデルを OpenCode でも使う。
  // modelPicked: 利用者がこの会話で選んだ。選んでいなければ OpenCode は Models の既定のモデルで始める。
  const [codeModel, setCodeModel] = useState("");
  const [modelPicked, setModelPicked] = useState(false);
  const pickedModelRef = useRef("");   // 選んだ（復元した）チャットのモデル。ランタイムの追従で上書きしない
  // ⚙️で選択中runtimeのendpoint（最後に追従した値）。変わったら手動選択より優先して切り替える。
  const [autoBase, setAutoBase] = useState<string>(saved.autoBase || "");
  // Web検索エンジンはSearXNG固定（ローカル・オンデマンド起動）
  const engine = "searxng";
  const searxngUrl = "";
  // 報告の結果の形（自動は勧めるだけで、切り替えるのは利用者）。前の版で選んだ調べ方・検索深度（deepStyle・deepDepth）は、書き戻して残し、読み替えて使う
  const [researchShape, setResearchShape] = useState<ResearchShapeId>(validShape(saved.researchShape) ?? oldChoice(saved.deepStyle).shape);
  const oldDeep = oldChoice(saved.deepStyle, saved.deepDepth).level;
  const [deepHistoryFor, setDeepHistoryFor] = useState<string | null>(null);
  const [deepSources, setDeepSources] = useState<string[]>(
    Array.isArray(saved.deepSources) ? saved.deepSources.filter((item: string) => item !== "rag") : ["web", "academic", "github", "direct"],
  );
  const [deepProjectPath, setDeepProjectPath] = useState<string>(saved.deepProjectPath || "");
  const [runTarget, setRunTarget] = useState<number | "">("");
  // OpenCodeモード: 新規（既定）/ CodeDEV既存 / 📁フォルダ（CodeDEV外はコピー取込）
  const [codeProject, setCodeProject] = useState("__new__");
  // 新しい作業場の元・開発対象・機能の上書き（＋メニューの「開発対象」と作業場の作成欄で共有する）
  const [wsSource, setWsSource] = useState("controldeck");
  const [wsTarget, setWsTarget] = useState("");                       // 空は元から決める（本体なら controldeck）
  const [wsCaps, setWsCaps] = useState<string[] | null>(null);        // null は開発対象の既定
  const [codeNewName, setCodeNewName] = useState(carried?.newName ?? "");
  const [codeFolderPath, setCodeFolderPath] = useState("");
  const [codePicker, setCodePicker] = useState(false);
  // 📎添付: 画像は次の送信でVLMへ、文書はアップロード時に会話コレクションへRAG登録済み
  const [attachments, setAttachments] = useState<{
    id: string; name: string; kind: "image" | "document" | "archive"; status: "uploading" | "ready"; preview?: string;
    /** 圧縮ファイルの中のファイル数 */
    files?: number;
    /** 0〜1。送り終わった文書は、資料への登録（サーバー側の処理）を待つ */
    progress?: number; size?: number;
  }[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [convId, setConvId] = useState<string>(() => new URLSearchParams(window.location.search).get("conversation") || (askText || askProject !== null ? "" : localStorage.getItem(machine.key(LS_CONV))) || "");   // 通知から開くとその会話
  useEffect(() => { setDeepHistoryFor(null); }, [convId]);
  const [conversationTitle, setConversationTitle] = useState(NEW_CHAT_TITLE);
  const [resolvedDecision, setResolvedDecision] = useState<AssistantPlan | null>(null);
  const [routing, setRouting] = useState(false);
  // 生成統計（右下表示）: フェーズ / tok/s / コンテキスト使用量
  const [genStats, setGenStats] = useState<GenStats | null>(null);
  // 返事の中のコマンドを Terminal で実行する確認のシート（▶ 実行）
  const [runRequest, setRunRequest] = useState<RunCommandRequest | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);

  const { data: runtimeEnvironment } = useQuery({
    queryKey: ["runtime-environment"],
    queryFn: () => hereApi<{ policy: { assistant_name: string } }>("/models/runtime-environment"),
  }, shellClient);
  const assistantName = runtimeEnvironment?.policy.assistant_name || "AIアシスタント";
  // 「この会話は秘密」（会話ごと・一方通行）。押した会話は外部への調査と外部の AI を使わない。解除の操作は無い
  const [confidential, setConfidential] = useState(false);
  const lockedConversationIds = useRef(new Set<string>());
  const rememberConversationLock = (id: string, locked: boolean) => {
    if (locked) lockedConversationIds.current.add(id);
    setConfidential(lockedConversationIds.current.has(id));
  };
  const [newSecret, setNewSecret] = useState(false);   // 新しい会話を、最初から秘密で始める
  const secret = confidential || (!convId && newSecret);
  const [knownPrivacyId, setKnownPrivacyId] = useState("");
  const [privacyLoadFailed, setPrivacyLoadFailed] = useState(false);
  const privacyPending = !!convId && knownPrivacyId !== convId;
  const protectedView = secret || privacyPending;
  // 鍵をかける入口はこのシート 1 つ（上の行の鍵・AI 設定・回答の下の印。金庫で続ける／この会話に鍵をかける／やめる）
  const [lockSheet, setLockSheet] = useState(false);
  const [lockBusy, setLockBusy] = useState(false);
  const { data: appMeta } = useMeta();
  const opencodeHere = !!appMeta?.enabled_features?.includes("opencode-v2") && can("terminal.use");
  const { data: opencodeThere } = useQuery({
    queryKey: ["opencode-status"],
    queryFn: () => api<{ feature?: { enabled?: boolean } }>("/opencode/status"),
    enabled: !here && can("terminal.use"),
    staleTime: 60_000,
  });
  const opencodeAvailable = here ? opencodeHere : !!opencodeThere?.feature?.enabled;
  // この機械で OpenCode の箱を作れない（全体が隔離の中で動く Mac など）ときも、チームはほかの機械で動かせる。
  // そのときの依頼書の下書きは、会話の LLM が作る（サーバーの team_draft.py。mode は chat のまま code_team を付けて送る）
  const teamMachines = useTeamMachines(here && can("terminal.use"));
  const draftsByChat = teamMachines?.opencode === false;
  const canTeam = here && (draftsByChat ? canRunTeams(teamMachines, protectedView) : opencodeAvailable);
  // ワークフローの作成と実行は、手元だけ
  const canFlow = here && can("workflows.edit");
  // 作業場所に選べる、ほかの機械のプロジェクト。この機械で OpenCode を使えなくても、相手があれば選べる
  const elsewhere = useProjectsElsewhere(can("terminal.use") && !protectedView, opencodeHere);
  const makePlaces = useMakePlaces(opencodeHere);
  const places = can("terminal.use") && !protectedView ? makePlaces : [];
  const codeOnlyAway = !opencodeAvailable && places.some((item) => item.id !== machine.id && item.state !== "off");
  // 作る場所に選んだ、寝ている機械。起きたら、そこへ移る
  const [sleeping, setSleeping] = useState("");
  const canCode = opencodeAvailable || codeOnlyAway;
  // 覚えていた機能が今は使えない（OpenCode を無効にした・権限が無い）ときは、選択を消さずに自動で動かす
  const modeChoice: AssistantModeChoice = (protectedView && (storedChoice === "gen" || storedChoice === "run"))
    || (storedChoice === "code" && !canCode)
    || (MODES.find((m) => m.id === storedChoice)?.needsEdit && !canFlow) ? "auto" : storedChoice;
  const { data: codeProjects } = useQuery({
    queryKey: ["opencode-projects"],
    queryFn: () => (opencodeAvailable ? api<CodeProjects>("/opencode/projects") : hereApi<CodeProjects>("/commander/team-projects")),
    enabled: opencodeAvailable || (draftsByChat && canTeam),
    staleTime: 30_000,
  });
  // 開発の作業場（開発用の箱）。自分のものだけ。OpenCode の作業フォルダに選べる
  const { data: workspaceList } = useQuery({
    queryKey: ["opencode-workspaces"],
    queryFn: () => api<{ workspaces: DevWorkspace[] }>("/opencode/workspaces"),
    enabled: opencodeAvailable,
    staleTime: 30_000,
  });
  const workspaces = workspaceList?.workspaces;
  // 会話の一覧の印。Project Lab の「作業場」タブと同じ API・同じキャッシュ（動いているものがあるときだけ見張る）
  const { data: wsProgress } = useQuery({
    queryKey: ["opencode-workspaces-progress"],
    queryFn: () => api<{ workspaces: WorkspaceProgressItem[]; active: number }>("/opencode/workspaces/progress"),
    enabled: opencodeAvailable,
    staleTime: 10_000,
    refetchInterval: (query) => ((query.state.data?.active ?? 0) > 0 ? 10_000 : false),
  });
  const workspaceStates = useMemo(() => Object.fromEntries(
    (wsProgress?.workspaces ?? []).flatMap((w) => (w.progress ? [[w.progress.conversation_id, w.progress] as const] : []))), [wsProgress]);
  const { data: conversations } = useQuery({
    queryKey: ["chat-conversations"],
    queryFn: () => readChats(machine),
  });
  const { rows: allConversations, away: awayMachines } = useAllConversations(conversations);
  // 診断用: 画面を開いた時刻と、会話の一覧が届いた時刻
  const openedAtRef = useRef(performance.now());
  const listLoadedAtRef = useRef(0);
  useEffect(() => {
    if (conversations && !listLoadedAtRef.current) listLoadedAtRef.current = performance.now();
  }, [conversations]);

  useEffect(() => {
    const current = conversations?.find((conversation) => conversation.id === convId);
    if (current) setConversationTitle(current.title);
  }, [conversations, convId]);

  // 永続チャット: マウント時に DB 会話を復元し、生成中メッセージがあれば購読を再開する。
  // これにより、生成中にブラウザを閉じても回答はサーバー側で保存され、再度開くと続きが見える。
  useEffect(() => {
    let cancelled = false;
    const openedAt = openedAtRef.current;
    (async () => {
      let id = convId;
      try {
        if (!id) {
          return; // 空の下書きは送信されるまでDBへ登録しない
        }
        const data = await api<{ conversation?: { confidential?: boolean; code_team?: boolean }; messages: PersistMsg[] }>(`/chat/conversations/${id}/messages`);
        if (cancelled || convIdRef.current !== id) return;
        if (!data.conversation) throw new Error("会話が見つかりません");
        setTeamMode(!!data.conversation.code_team);
        rememberConversationLock(id, !!data.conversation.confidential);
        setKnownPrivacyId(id);
        const fetchedAt = performance.now();
        const restored = data.messages.map((m) => restoreMessage(machine, id, m));
        if (restored.length > 0) setMessages(restored);
        restoreCodeProject(data.messages, id);
        // 診断: 開いてから会話が描かれるまで（2 フレーム後＝描画が済んだ時点）を送る
        requestAnimationFrame(() => requestAnimationFrame(() => {
          const renderedAt = performance.now();
          window.setTimeout(() => reportClientTiming("assistant_open", openedAt, {
            messages_ms: fetchedAt - openedAt, rendered_ms: renderedAt - openedAt,
            list_ms: listLoadedAtRef.current ? listLoadedAtRef.current - openedAt : -1,
            message_count: restored.length,
          }), 1500);
        }));
        // 生成中のまま残っているメッセージを購読再開
        const gen = data.messages.find((m) => m.role === "assistant" && m.status === "generating");
        if (gen) {
          setBusy(true);
          streamMessage(gen.id).finally(() => setBusy(false));
        }
      } catch (e) {
        if (cancelled || convIdRef.current !== id) return;
        if (e instanceof ApiError && e.status === 404) {
          // 覚えていた会話がもう無い（消した・本体のデータが入れ替わった）。行き止まりにせず、新しいチャットにする
          newConversation();
          show("前に開いていた会話は、ここにはありません。新しいチャットを開きました");
          return;
        }
        // 取得失敗を「通常の会話」と扱わない。再読み込み/履歴から開くまで送信しない。
        setPrivacyLoadFailed(true);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    localStorage.setItem(machine.key(LS_KEY), JSON.stringify({ baseUrl, model, autoBase, deepDepth: saved.deepDepth, deepStyle: saved.deepStyle, researchShape, deepSources, deepProjectPath }));
  }, [baseUrl, model, autoBase, saved, researchShape, deepSources, deepProjectPath]);

  // SearXNG は基本停止・使う時だけ起動。検索系モード + SearXNG 選択時に先読み起動して
  // 実際の検索でコールドスタート（2〜3 秒）を待たずに済むようにする
  useEffect(() => {
    const detected = modeChoice === "auto" || modeChoice === "investigate"
      ? detectAssistantMode(input, [], canFlow, opencodeAvailable).mode : modeChoice;
    if (here && !protectedView && !lockBusy && (detected === "web" || detected === "deep" || detected === "research") && engine === "searxng" && !searxngUrl) {
      api("/chat/searxng-warmup", { method: "POST" }).catch(() => {});
    }
  }, [here, protectedView, lockBusy, modeChoice, input, engine, searxngUrl, canFlow]);

  useEffect(() => {
    if (!stickToBottomRef.current) return;
    const frame = requestAnimationFrame(() => {
      const element = scrollRef.current;
      if (element) element.scrollTop = element.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [messages]);

  const leftRef = useRef(false);   // 画面を離れた。閉じた流れを、つなぎ直さない（相手の機械を使い続けない）
  useEffect(() => {
    leftRef.current = false;
    return () => {
      leftRef.current = true;
      wsRef.current?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // LLM エンドポイント自動検出
  const { data: endpoints } = useQuery({
    queryKey: ["llm-endpoints"],
    queryFn: () => api<{ base_url: string; models: string[]; managed?: boolean; selected?: boolean; selected_runtime?: string;
      /** 「auto」が今解かれるモデル（ゲートウェイの転送と同じ解き方）。解けなければ null。 */
      auto_resolves_to?: { alias: string; name: string; runtime: string; loaded: boolean } | null;
      /** 外部のフロンティアモデル（AI アシスタントからの送信を許可したときだけ並ぶ）。 */
      external_models?: { id: string; name: string; provider: string }[];
      /** 利用者が付けたモデルの表示名（ゲートウェイでの名前 → 表示名）。 */
      model_labels?: Record<string, string> }[]>("/workflows/llm-endpoints"),
    staleTime: 60_000,
    enabled: canFlow,
  });
  // ⚙️の選択runtime（selected=true）へ追従する。選択が前回追従時から変わったら
  // 保存済みの接続先とモデルを上書きし、同じ選択のままなら手動指定を尊重する。
  // ゲートウェイはランタイムを変えてもアドレスが同じなので、Models で選んだ
  // ランタイムも追従の鍵に含める。変わったらモデルを auto（選んだランタイム）へ戻す。
  useEffect(() => {
    if (!endpoints?.length) return;
    const preferred = endpoints.find((ep) => ep.selected) ?? endpoints[0];
    if (!preferred) return;
    const followKey = preferred.selected_runtime ? `${preferred.base_url}#${preferred.selected_runtime}` : preferred.base_url;
    if (followKey !== autoBase || !model) {
      setAutoBase(followKey);
      setBaseUrl(preferred.base_url);
      // 会話で選んだモデル（復元した・自分で選んだ）が使えるなら、ランタイムの追従で「auto」へ戻さない
      if (pickedModelRef.current && preferred.models.includes(pickedModelRef.current)) setModel(pickedModelRef.current);
      else if (followKey !== autoBase && preferred.models.includes("auto")) setModel("auto");
      // 外部のモデルを既定にはしない（送信は利用者が自分で選んだときだけ）。
      else if (!preferred.models.includes(model)) {
        const external = new Set((preferred.external_models ?? []).map((item) => item.id));
        setModel(preferred.models.find((item) => !external.has(item)) ?? "");
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [endpoints]);

  // フロー実行モード用のワークフロー一覧
  const { data: workflows } = useQuery({
    queryKey: ["workflows"],
    queryFn: () => hereApi<Array<{ id: number; name: string }>>("/workflow-runner"),
    enabled: here && can("workflows.run"),
  });

  // 会話の流れ: OpenCode が作業中か、引き継ぐ回答があるか（ボタンを押さずに引き継ぐ判定に使う）
  const isCodeAnswer = (m: Msg) => m.answeredBy === "code" || (m.tools?.length ?? 0) > 0 || (m.permissions?.length ?? 0) > 0;
  const lastCodeIndex = messages.reduce((last, m, i) => (isCodeAnswer(m) ? i : last), -1);
  const inCodeConversation = lastCodeIndex >= 0;
  const [teamMode, setTeamMode] = useState(false);
  // ＋の Nexarch の入切は会話に持つ（別の端末で開いても同じ。2026-12-20）。会話がまだ無いうちは手元だけ、最初の送信で保存される
  const setTeamModeFor = (on: boolean) => {
    setTeamMode(on);
    if (convId) {
      void api(`/chat/conversations/${convId}`, { method: "PATCH", json: { code_team: on } })
        .catch(() => show("Nexarch の入切を保存できませんでした", "error"));
    }
  };
  useEffect(() => { if (!convId) setTeamMode(false); }, [convId]);
  const pendingHandoff = messages.slice(lastCodeIndex + 1).some((m) => m.role === "assistant" && !m.streaming && m.content.trim());
  const conversationContext = { inCodeConversation, hasAnswers: pendingHandoff };
  const archiveWaiting = attachments.some((a) => a.kind === "archive" && a.status === "ready");
  // プランは OpenCode の機能。プラン中は、調査は「調べて計画」、自動のチャットも OpenCode の計画として扱う。
  // 2026-11-18 利用者「調査とプランを選べるが、プロジェクトを選べない。どこに書き込まれるのか」
  // OpenCode は明示的に選んだときだけ（2026-11-20 利用者）。プランは＋か Shift+Tab で選ぶ明示の指定なので、
  // 調査・自動と組み合わせても効く（調べた結果で OpenCode が計画する）。語や会話の流れでは OpenCode へ回さない
  // 画像も OpenCode に渡す（読めないモデルなら送るときにサーバーが知らせる。2026-11-20 利用者の依頼）
  const plansInOpenCode = !secret && codeAgent === "plan" && opencodeAvailable;
  // USB 機器の設定の対象: CodeDEV の名前付きプロジェクトだけ（作業場・新規・取り込み前のフォルダは対象外）
  const usbProject = codeProjects?.projects.some((p) => p.name === codeProject) ? codeProject : "";
  const detected = detectAssistantMode(input, workflows ?? [], canFlow, opencodeAvailable, conversationContext);
  const autoDecision = secret
    ? { mode: "chat" as const, reason: "秘密の会話はローカル LLM で続けます" }
    : plansInOpenCode && (detected.mode === "chat" || SEARCH_MODES.includes(detected.mode))
    ? { mode: "code" as const, research: SEARCH_MODES.includes(detected.mode), reason: "プランは OpenCode で作ります" }
    : detected;
  // OpenCode の代わりに会話の LLM が依頼書を書く回（自動・チャットのとき。調査などを選んでいる間は、そちらを優先する）
  const draftsTeam = (choice: string) => teamMode && draftsByChat && canTeam && ["auto", "chat", "code"].includes(choice);
  const displayedDecision = draftsTeam(modeChoice) ? { mode: "chat" as const, reason: "AI チームへの依頼書の下書きを作ります" } : secret || input.trim() || archiveWaiting ? autoDecision : (resolvedDecision ?? autoDecision);
  const effectiveMode: Mode = modeChoice === "auto" ? displayedDecision.mode
    : modeChoice === "investigate"
      ? plansInOpenCode ? "code" : researchMode(researchDepth, papers, displayedDecision.mode)
      : modeChoice;
  // USB 機器を渡す操作は＋の中（2026-11-29 利用者「USB 接続許可もプラスメニューにて操作したい」）。
  // 以前の作業フォルダの横の札と同じく、OpenCode の作業フォルダを出している間だけ（機器の一覧を見に行くのもその間だけ）
  const projectUsb = useProjectUsb(effectiveMode === "code" ? usbProject : "");

  // モデルの一覧（種類ごとのまとまり）。OpenCode で使うモデルは、選んだモデル → Models の既定 → 従来の順番、の順
  const { data: choices } = useModelChoices(can("workflows.edit"), convId || null, protectedView);
  // 鍵つき一覧の管理下ローカルモデルだけを採用する。未取得・失敗時にも外部モデルを表示/送信しない。
  const secretGroups = (choices?.secret ? choices.groups : []).filter((group) => group.id === "local")
    .map((group) => ({ ...group, models: group.models.filter((item) => !item.external && item.chat) }));
  const managedEndpoint = endpoints?.find((ep) => ep.managed);
  const secretBase = choices?.secret ? choices.base_url : managedEndpoint?.base_url;
  const secretSelection = storedChoice === "code" && codeModel ? codeModel : model;
  const isSecretLocal = secretGroups.some((group) => group.models.some((item) => item.id === secretSelection))
    || (!choices?.secret && managedEndpoint?.models.includes(secretSelection)
      && !managedEndpoint.external_models?.some((item) => item.id === secretSelection));
  const activeModel = protectedView ? (isSecretLocal ? secretSelection : "auto") : model;
  // 相手の機械へは接続先を送らない（相手が自分の既定の接続先を使う。一覧が届く前にすぐ送っても、手元の接続先が混ざらない）
  const activeBase = !here ? undefined : protectedView ? secretBase ?? "" : baseUrl;
  const autoTarget = endpoints?.find((ep) => ep.base_url === activeBase)?.auto_resolves_to ?? null;
  // 「自動」の行き先: 最後の返事を作った機械とモデル（応答にある事実）。まだ無ければ、この機械で使う見込みのモデル
  const answered = [...messages].reverse().find((m) => m.role === "assistant" && m.answered)?.answered;
  const autoName = (answered?.auto && [answered.away && answered.machine, findChoice(choices, answered.model)?.name ?? answered.model].filter(Boolean).join(" · "))
    || autoTarget?.name;
  const modelPill = activeModel === "auto" && autoName ? `auto（${autoName}）` : activeModel;
  const modelSettled = secret || modelPicked || messages.some((m) => m.role === "user");
  const defaultChoice = defaultChoiceId(choices);
  // まだ選んでいない新しい会話では、そのプロジェクトで前に使ったモデルから始める（今は動かない物なら、使わない）
  const before = modelSettled || protectedView || effectiveMode !== "code" ? undefined
    : findChoice(choices, codeProjects?.projects.find((p) => p.name === codeProject)?.model ?? "");
  const projectModel = before?.code && !before.off ? before.id : "";
  /** 「〇〇 の AI」に分けて出すときの、この画面の機械の名前（分けないときは null） */
  const own = protectedView ? null : ownMachine(choices, here ? "" : machineName);
  // 既定も前の物も無ければ、この機械で最後に使ったモデル（動かなければ「自動」）。入力欄の上に出ている物を、そのまま使う
  const lastUsed = findChoice(choices, model);
  const carriedModel = modelSettled || own === null || effectiveMode !== "code" || projectModel || defaultChoice ? ""
    : lastUsed?.code && !lastUsed.off ? lastUsed.id : findChoice(choices, "auto")?.id ?? "";
  const modelExplicit = modelSettled || !!projectModel || (!!carriedModel && carriedModel !== "auto");
  const codeEffective = protectedView ? activeModel : codeModel || (modelSettled ? model : projectModel || defaultChoice || carriedModel);
  const codeNoticeRef = useRef("");
  useEffect(() => {
    // OpenCode に切り替えたとき、いまのモデルが OpenCode で使えなければ、Models の既定へ置き換えて 1 行出す
    if (protectedView || effectiveMode !== "code" || !choices) return;
    const current = findChoice(choices, codeEffective);
    if (!current || current.code || codeNoticeRef.current === current.id) return;
    codeNoticeRef.current = current.id;
    const fallback = findChoice(choices, defaultChoice);
    if (fallback?.code) {
      setCodeModel(fallback.id);
      show(`OpenCode では${current.name}が使えないので${fallback.name}にします`);
    } else {
      show(`OpenCode では${current.name}が使えないので、OpenCode の既定のモデルにします`);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [protectedView, effectiveMode, codeEffective, choices]);
  const pickModel = (choice: { id: string; name: string; chat: boolean; code: boolean }) => {
    setModelPicked(true);
    if (choice.chat) {
      setModel(choice.id);
      pickedModelRef.current = choice.id;
      if (choices?.base_url) setBaseUrl(choices.base_url);
      setCodeModel("");
      codeNoticeRef.current = "";
    } else {
      setCodeModel(choice.id);
      if (effectiveMode !== "code") show(`${choice.name}は OpenCode のときに使います。ふつうのチャットは今のモデルのままです`);
    }
  };

  const append = (m: Msg) => setMessages((prev) => [...prev, m]);
  const patchLast = (fn: (m: Msg) => Msg) =>
    setMessages((prev) => prev.map((m, i) => (i === prev.length - 1 ? fn(m) : m)));

  /** 永続チャット: assistant メッセージの生成を購読する（切断してもサーバーは継続）。
   * 対象メッセージ（messageId 一致）へ delta/thinking を書き込む。 */
  const streamMessage = (messageId: string, streamConversationId = convIdRef.current) => {
    setGenStats(null);   // 前の回答の「完了」を残さない（段階はサーバーからすぐ届く）
    return streamMessageInner(messageId, streamConversationId);
  };
  const streamMessageInner = (messageId: string, streamConversationId: string) =>
    new Promise<void>((resolve) => {
      const patchMsg = (fn: (m: Msg) => Msg) =>
        setMessages((prev) => prev.map((m) => (m.messageId === messageId ? fn(m) : m)));
      let attempts = 0;
      let settled = false;
      let pendingContent = "";
      let pendingThinking = "";
      let flushTimer = 0;
      const flush = () => {
        window.clearTimeout(flushTimer);
        flushTimer = 0;
        if (!pendingContent && !pendingThinking) return;
        const content = pendingContent;
        const thinking = pendingThinking;
        pendingContent = "";
        pendingThinking = "";
        patchMsg((m) => {
          // OpenCode の回答だけ並びを持つ（flush の前に種類が変わったら先に flush しているので、1 回の flush は 1 種類）
          let timeline = m.timeline;
          if (m.answeredBy === "code") {
            if (thinking) timeline = extendTimeline(timeline, "t", (m.thinking ?? "").length, thinking.length);
            if (content) timeline = extendTimeline(timeline, "x", m.content.length, content.length);
          }
          return { ...m, content: m.content + content, thinking: (m.thinking ?? "") + thinking, timeline };
        });
      };
      const scheduleFlush = () => {
        if (!flushTimer) flushTimer = window.setTimeout(flush, 40);
      };
      const connect = () => {
        const ws = new WebSocket(machine.ws(`/chat/messages/${messageId}/stream`));
        wsRef.current = ws;
        let receivedDone = false;
        ws.onopen = () => patchMsg((m) => ({ ...m, connectionState: "live", streaming: true }));
        ws.onmessage = (ev) => {
          const d = JSON.parse(ev.data);
          if (d.type === "snapshot") {
            flush();
            patchMsg((m) => ({ ...m, content: d.content, thinking: d.thinking || undefined,
              timeline: Array.isArray(d.timeline) && d.timeline.length ? d.timeline : m.timeline,
              progress: restoreResearchProgress(m.progress, d.research_progress),
              changes: Array.isArray(d.changes) && d.changes.length ? d.changes : m.changes,
              // 切れている間に 1 度だけ流れた記録。無いときは、いま出しているものを残す
              ...(Array.isArray(d.sources) && d.sources.length ? { kind: "sources" as const, sources: d.sources } : {}),
              ...(Array.isArray(d.tools) && d.tools.length ? { tools: d.tools as OpenCodeTool[] } : {}),
              ...(Array.isArray(d.permissions) && d.permissions.length ? { permissions: d.permissions as OpenCodePermission[] } : {}),
              ...(Array.isArray(d.todos) && d.todos.length ? { todos: d.todos as OpenCodeTodo[] } : {}) }));
          } else if (d.type === "delta") {
            if (pendingThinking) flush();   // 種類が変わる所で区切る（思考と本文の順番を保つ）
            pendingContent += d.content;
            scheduleFlush();
          } else if (d.type === "thinking") {
            if (pendingContent) flush();
            pendingThinking += d.content;
            scheduleFlush();
          } else if (d.type === "stats") {
            setGenStats({
              phase: d.phase || "", tokPerSec: d.tok_per_sec ?? 0, genTokens: d.gen_tokens ?? 0,
              promptTokens: d.prompt_tokens ?? null, contextMax: d.context_max ?? null, detail: d.detail || "",
              usedTokens: d.used_tokens ?? null, waking: d.waking || undefined, turn: d.waking ? messageId : undefined,
            });
          } else if (d.type === "todos") {
            patchMsg((m) => ({ ...m, todos: d.todos as OpenCodeTodo[] }));
          } else if (d.type === "changes") {
            patchMsg((m) => ({ ...m, changes: d.changes as CodeChange[] }));
          } else if (d.type === "handoff") {
            // 会話の LLM が OpenCode に任せた。ここからは OpenCode の回答（チャットの途中の本文は捨てる）
            pendingContent = "";
            pendingThinking = "";
            tts.stop();
            patchMsg((m) => ({ ...m, content: "", thinking: undefined, timeline: [], answeredBy: "code", agent: "build",
              autoHandoff: String(d.task ?? "") }));
          } else if (d.type === "steer") {
            flush();
            const id = typeof d.id === "string" ? d.id : undefined;
            patchMsg((m) => {
              const timeline = m.timeline ?? [];
              if (id && timeline.some((entry) => entry.k === "n" && entry.id === id)) return m;
              return { ...m, timeline: [...timeline, { k: "n" as const, id, text: String(d.text ?? "") }] };
            });
          } else if (d.type === "sources") patchMsg((m) => ({ ...m, kind: "sources", sources: d.sources }));
          else if (d.type === "plan") patchMsg((m) => ({ ...m, plan: d.plan }));
          else if (d.type === "compaction") patchMsg((m) => ({ ...m, compaction: d }));
          else if (d.type === "tool") {
            flush();   // 道具より前に届いた思考・本文を先に並べる
            patchMsg((m) => {
              const tool = d.tool as OpenCodeTool;
              const tools = m.tools ?? [];
              const known = tools.some((t) => t.id === tool.id);
              // 道具が届くのは OpenCode だけ。準備中に開き直した発言はまだ印が無いので、ここで付ける。
              // それまでの思考は 1 つのまとまりとして並びの先頭に置く
              const base = m.timeline?.length ? m.timeline
                : [...(m.thinking ? [{ k: "t" as const, from: 0, to: m.thinking.length }] : []),
                  ...(m.content ? [{ k: "x" as const, from: 0, to: m.content.length }] : [])];
              return { ...m, answeredBy: "code", tools: known ? tools.map((t) => (t.id === tool.id ? mergeTool(t, tool) : t)) : [...tools, tool],
                timeline: known ? (m.timeline ?? base) : [...base, { k: "u", id: tool.id }] };
            });
          }
          else if (d.type === "permission") patchMsg((m) => {
            const item = d.permission as OpenCodePermission;
            const list = m.permissions ?? [];
            return { ...m, permissions: list.some((p) => p.id === item.id)
              ? list.map((p) => (p.id === item.id ? { ...p, ...item } : p)) : [...list, item] };
          });
          else if (d.type === "memory") patchMsg((m) => ({ ...m, memoryUsed: { count: Number(d.count) || 0, ids: Array.isArray(d.ids) ? d.ids.map(Number) : [] } }));
          else if (d.type === "answered") patchMsg((m) => ({ ...m, answered: { machine: d.machine, model: d.model, away: Boolean(d.away), auto: Boolean(d.auto), ...(d.note ? { note: String(d.note) } : {}) } }));
          else if (d.type === "auto_confidential") {
            // 守るデータを読んで、会話が自動でロックされた。知らせを回答に出し、鍵の印とモデルの一覧（ローカルだけ）もすぐそろえる
            patchMsg((m) => ({ ...m, autoConfidential: String(d.notice ?? "") || "守るデータ（規格・自分のアイデア）を読みました。" }));
            if (streamConversationId === convIdRef.current) rememberConversationLock(streamConversationId, true);
            qc.invalidateQueries({ queryKey: ["chat-conversations"] });
          }
          else if (d.type === "protected_hidden") patchMsg((m) => ({ ...m, protectedHidden: Number(d.count) || undefined }));
          else if (d.type === "progress" && d.phase === "offline") patchMsg((m) => ({ ...m, confidentialAnswer: true }));
          else if (d.type === "progress") patchMsg((m) => ({
            ...m, progress: [...(m.progress ?? []), { phase: d.phase, label: d.label, iteration: d.iteration, details: d.details }],
          }));
          else if (d.type === "done") {
            receivedDone = true;
            flush();
            // この回で作った下書きの札を、次の取り直し（20 秒おき）まで待たせない
            if (streamConversationId === convIdRef.current) void qc.invalidateQueries({ queryKey: ["commander-teams", "summary"] });
            patchMsg((m) => ({
              ...m, streaming: false, persistStatus: settledStatus(d.status),
              diagramReplyCompleted: m.role === "assistant" && d.reply_completed === true,
              knowledgeSources: m.role === "assistant" && d.reply_completed === true ? knowledgeReplySources(d.knowledge_sources) : undefined,
              outputImages: replyImages(machine, String(d.conversation_id ?? ""), messageId, d.output_images) ?? m.outputImages,
              error: typeof d.error === "string" && d.error ? d.error : m.error, connectionState: "live",
              // Deep Research の調査の形・確認待ちの計画（読み直さなくても表・図・前提を出す）
              shape: d.shape && typeof d.shape === "object" && d.reply_completed === true ? { ...d.shape, assumptions: d.shape.assumptions ?? [] } : m.shape,
              deepPlan: d.deep_plan && typeof d.deep_plan === "object" ? d.deep_plan : m.deepPlan,
            }));
          } else if (d.type === "error") {
            receivedDone = true;
            flush();
            patchMsg((m) => ({ ...m, content: m.content + `\n⚠️ ${d.message}`, streaming: false }));
          }
        };
        ws.onclose = (event) => {
          flush();
          const refused = machine.closed(event);
          if (receivedDone || settled || leftRef.current) {
            if (!settled) { settled = true; resolve(); }
            return;
          }
          if (refused) {
            settled = true;
            patchMsg((m) => ({ ...m, content: `${m.content}\n⚠️ ${refused}`, streaming: false, connectionState: undefined }));
            resolve();
          } else if (attempts < 5) {
            attempts += 1;
            patchMsg((m) => ({ ...m, connectionState: "reconnecting", streaming: true }));
            window.setTimeout(connect, Math.min(500 * 2 ** (attempts - 1), 5000));
          } else {
            settled = true;
            patchMsg((m) => ({ ...m, streaming: false, connectionState: "reconnecting" }));
            resolve();
          }
        };
        ws.onerror = () => ws.close();
      };
      connect();
    });

  /** 会話の作業フォルダを戻す: 最後の OpenCode の回答が動いたプロジェクト。2026-11-18 利用者
   *  「AI アシスタントを閉じて戻ると作業フォルダの設定が外れる」。画面の中だけで覚えていたので、既定の新規作成に戻っていた。 */
  const restoreCodeProject = (rows: PersistMsg[], conversationId: string) => {
    const last = [...rows].reverse().find((m) => m.role === "assistant" && m.meta?.mode === "code" && m.meta?.project_path);
    // 機能の固定・調査の深さ・プランは会話ごとに戻す（この端末の選択 → 送った発言の記録の順）
    const sentRow = [...rows].reverse().find((m) => m.role === "user" && m.meta?.mode_choice);
    const sent = sentRow?.meta;
    const prefs = resolveConversationPrefs(conversationId, {
      choice: validChoice(sent?.mode_choice), depth: sent?.research_depth, papers: sent?.research_papers,
      agent: sent?.agent_choice === "plan" || sent?.agent_choice === "build" ? sent.agent_choice : undefined,
    }, sentRow?.id ?? "", rows.map((m) => m.id), oldDeep);
    setModeChoice(prefs.choice ?? "auto");
    // 会話のモデルも戻す（別の端末・再読み込みでも同じ。送った発言の記録から）
    const modelRow = [...rows].reverse().find((m) => m.role === "user" && m.meta?.model_choice);
    setModelPicked(Boolean(modelRow));
    codeNoticeRef.current = "";
    pickedModelRef.current = modelRow?.meta?.model_choice ?? "";
    if (modelRow?.meta?.model_choice) setModel(modelRow.meta.model_choice);
    const codePick = modelRow?.meta?.code_model;
    setCodeModel(codePick && codePick !== modelRow?.meta?.model_choice ? codePick : "");
    setResearchDepth(prefs.depth ?? "auto");
    setPapers(prefs.papers ?? false);
    returnChoiceRef.current = null;
    setCodeAgent(prefs.agent ?? (last?.meta?.agent === "plan" ? "plan" : "build"));
    const path = last?.meta?.project_path;
    if (!path) {
      // OpenCode を使っていない会話に、別の会話で選んだフォルダを持ち越さない（知らない場所で作業しない）
      setCodeProject("__new__");
      setCodeNewName("");
      setCodeFolderPath("");
      return;
    }
    const workspace = workspaces?.find((w) => w.repo_path === path);
    if (workspace) {
      setCodeProject(workspaceValue(workspace.name));
      setCodeNewName("");
      setCodeFolderPath("");
      return;
    }
    const name = path.split("/").pop() ?? "";
    const listed = codeProjects?.projects.some((p) => p.name === name && (p.path === path || codeProjects.root.replace(/\/+$/, "") === path.slice(0, -name.length - 1)));
    if (listed) {
      setCodeProject(name);
    } else if (!codeProjects || !workspaces) {
      // 一覧がまだ届いていない。フォルダとして持っておき、一覧が届いたら名前に直す（下の useEffect）
      setCodeFolderPath(path);
      setCodeProject("__folder__");
    } else {
      // 消した・名前を変えた・CodeDEV の外のフォルダは選び直さない。別の会話の選択も残さない
      // （未選択で送ると、サーバーがこの会話の最後のフォルダが残っていれば続ける）
      setCodeProject("__new__");
      setCodeFolderPath("");
    }
    setCodeNewName("");
  };

  // プロジェクトの一覧が後から届いたら、CodeDEV の中のフォルダ指定はプロジェクト名の選択に直す
  useEffect(() => {
    if (codeProject !== "__folder__" || !codeProjects || !workspaces) return;
    const workspace = workspaces.find((w) => w.repo_path === codeFolderPath);
    if (workspace) {
      setCodeProject(workspaceValue(workspace.name));
      setCodeFolderPath("");
      return;
    }
    const root = codeProjects.root.replace(/\/+$/, "");
    const name = codeFolderPath.split("/").pop() ?? "";
    const listed = codeProjects.projects.some((p) => p.name === name && (p.path === codeFolderPath || codeFolderPath === `${root}/${name}`));
    if (listed) {
      setCodeProject(name);
      setCodeFolderPath("");
    }
  }, [codeProjects?.root, workspaces, codeProject, codeFolderPath]);

  /** again: 同じ会話を読み直す（相手の機械が起きたとき）。書きかけの添付は残す。 */
  const openConversation = async (id: string, again = false): Promise<boolean> => {
    if (!id || (id === convId && !privacyPending && !again) || busy) return false;
    wsRef.current?.close();
    const data = await api<{ conversation: ConversationSummary; messages: PersistMsg[] }>(`/chat/conversations/${id}/messages`);
    const restored = data.messages.map((message) => restoreMessage(machine, id, message));
    localStorage.setItem(machine.key(LS_CONV), id);
    if (!again) setAttachments([]); // 別の会話の添付を持ち越さない
    setConvId(id);
    rememberConversationLock(id, !!data.conversation.confidential);
    setKnownPrivacyId(id);
    setPrivacyLoadFailed(false);
    setConversationTitle(data.conversation.title);
    setMessages(restored);
    restoreCodeProject(data.messages, id);
    const generating = data.messages.find((message) => message.role === "assistant" && message.status === "generating");
    if (generating) {
      setBusy(true);
      streamMessage(generating.id, id).finally(() => setBusy(false));
    }
    return true;
  };

  // 読み直したとき・リンクを渡したときに、同じ機械の同じ会話が開くようにする
  useEffect(() => { keepConversationInUrl(convId, here); }, [convId, here]);
  // 相手の機械とまたつながったら、開いている会話を読み直す（切れている間に進んだ回答を拾う）
  const wasReady = useRef(machineReady);
  useEffect(() => {
    if (machineReady && !wasReady.current && convId) void openConversation(convId, true).catch(() => setPrivacyLoadFailed(true));
    wasReady.current = machineReady;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [machineReady]);

  const resetConversationChoices = () => {
    setMemFlagsNew(NO_MEMORY_FLAGS);
    setModeChoice("auto");
    setResearchDepth("auto");
    setPapers(false);
    setCodeAgent("build");
    setModelPicked(false);
    setCodeModel("");
    pickedModelRef.current = "";
    codeNoticeRef.current = "";
    setResolvedDecision(null);
    returnChoiceRef.current = null;
    setCodeProject("__new__");   // 作業フォルダも会話ごと
    placeSettled.current = false;
    setSleeping("");
    setCodeNewName("");
    setCodeFolderPath("");
  };

  const newConversation = () => {
    if (busy) return;
    wsRef.current?.close();
    localStorage.removeItem(machine.key(LS_CONV));
    setConvId("");
        setConfidential(false);
    setConversationTitle(NEW_CHAT_TITLE);
    setMessages([]);
    setAttachments([]); // 前の会話の添付を持ち越さない
    resetConversationChoices(); // 機能の固定・プランは会話ごと（新しい会話へ持ち越さない）
    setGenStats(null);
    setHistoryOpen(false);
    // シートが閉じるときに元のボタンへフォーカスを戻すので、その後で入力欄へ
    window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 50);
  };

  // 履歴には、ほかの機械の会話も並ぶ。行の操作は、その会話のある機械へ頼み、その機械の控えを直す
  const placeOf = (conversation: ConversationSummary) => (conversation.on === undefined ? machine : machineOf(conversation.on));
  const isOpen = (conversation: ConversationSummary) => conversation.id === convIdRef.current && placeOf(conversation) === machine;
  const reloadList = (conversation: ConversationSummary) => void clientOf(placeOf(conversation).id).invalidateQueries({ queryKey: ["chat-conversations"] });
  const renameConversation = async (conversation: ConversationSummary, title: string) => {
    const next = title.trim();
    if (!conversation.id || !next) return;
    try {
      await placeOf(conversation).api(`/chat/conversations/${conversation.id}`, { method: "PATCH", json: { title: next } });
      if (isOpen(conversation)) setConversationTitle(next);
      reloadList(conversation);
      show("会話名を変更しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "会話名を変更できませんでした", "error");
    }
  };

  const [deletingConversation, setDeletingConversation] = useState<ConversationSummary | null>(null);
  const japaneseRetentionCopy = navigator.language.toLowerCase().startsWith("ja");
  const [deleteMemories, setDeleteMemories] = useState(false);   // 「この会話から作った記憶も消す」
  const confirmDeleteConversation = async () => {
    const target = deletingConversation;
    const withMemories = deleteMemories;
    setDeletingConversation(null);
    setDeleteMemories(false);
    if (!target) return;
    try {
      await placeOf(target).api(`/chat/conversations/${target.id}${withMemories ? "?delete_memories=true" : ""}`, { method: "DELETE" });
      if (isOpen(target)) {
        wsRef.current?.close();
        localStorage.removeItem(machine.key(LS_CONV));
        setConvId("");
        setConfidential(false);
        setConversationTitle(NEW_CHAT_TITLE);
        setMessages([]);
        setAttachments([]); // 消した会話の添付を持ち越さない
        resetConversationChoices();
      }
      reloadList(target);
      show("会話を削除しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "会話を削除できませんでした", "error");
    }
  };

  // ---- 履歴のスワイプ: 右でアーカイブ、左で削除（確認なし・数秒は「元に戻す」） ----
  const [showArchived, setShowArchived] = useState(false);
  const { data: archivedConversations } = useQuery({
    queryKey: ["chat-conversations", "archived"],
    queryFn: () => api<ConversationSummary[]>("/chat/conversations?archived=true"),
    enabled: showArchived,
  });
  const pendingDeletes = useRef(new Map<string, { conversation: ConversationSummary; timer: number }>());
  const pendingKey = (conversation: ConversationSummary) => `${placeOf(conversation).id}:${conversation.id}`;
  const leaveIfCurrent = (conversation: ConversationSummary) => {
    if (!isOpen(conversation)) return;
    wsRef.current?.close();
    localStorage.removeItem(machine.key(LS_CONV));
    setConvId("");
        setConfidential(false);
    setConversationTitle(NEW_CHAT_TITLE);
    setMessages([]);
    setAttachments([]);
    resetConversationChoices();
  };
  const dropFromLists = (conversation: ConversationSummary) => {
    for (const key of [["chat-conversations"], ["chat-conversations", "archived"]]) {
      clientOf(placeOf(conversation).id).setQueryData<ConversationSummary[]>(key, (list) => list?.filter((item) => item.id !== conversation.id));
    }
  };
  const archiveConversation = async (conversation: ConversationSummary, archived: boolean) => {
    dropFromLists(conversation);
    if (archived) leaveIfCurrent(conversation);
    try {
      await placeOf(conversation).api(`/chat/conversations/${conversation.id}`, { method: "PATCH", json: { archived } });
      show(archived ? `「${conversation.title}」をアーカイブしました` : `「${conversation.title}」を戻しました`, "success",
        archived ? { label: "元に戻す", onClick: () => void archiveConversation(conversation, false) } : undefined);
    } catch (e) {
      show(e instanceof Error ? e.message : "アーカイブできませんでした", "error");
    } finally {
      reloadList(conversation);
    }
  };
  const flushDelete = async (conversation: ConversationSummary) => {
    pendingDeletes.current.delete(pendingKey(conversation));
    try {
      await placeOf(conversation).api(`/chat/conversations/${conversation.id}`, { method: "DELETE" });
    } catch (e) {
      show(e instanceof Error ? e.message : "会話を削除できませんでした", "error");
      reloadList(conversation);
    }
  };
  const swipeDeleteConversation = (conversation: ConversationSummary) => {
    // すぐ一覧から消し、6 秒後に本当に消す（その間は「元に戻す」で取り消せる）
    dropFromLists(conversation);
    leaveIfCurrent(conversation);
    const timer = window.setTimeout(() => void flushDelete(conversation), 6000);
    pendingDeletes.current.set(pendingKey(conversation), { conversation, timer });
    show(`「${conversation.title}」を削除しました`, "success", {
      label: "元に戻す",
      onClick: () => {
        window.clearTimeout(timer);
        pendingDeletes.current.delete(pendingKey(conversation));
        reloadList(conversation);
      },
    }, 6000);
  };
  // 画面を離れる・閉じるときは、待っている削除をすぐ済ませる
  useEffect(() => {
    const flushAll = () => {
      for (const { conversation, timer } of pendingDeletes.current.values()) {
        window.clearTimeout(timer);
        void fetch(placeOf(conversation).url(`/chat/conversations/${encodeURIComponent(conversation.id)}`), {
          method: "DELETE", credentials: "same-origin", keepalive: true, headers: { "X-Requested-With": "ControlDeck" },
        });
      }
      pendingDeletes.current.clear();
    };
    window.addEventListener("pagehide", flushAll);
    return () => {
      window.removeEventListener("pagehide", flushAll);
      flushAll();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---- 履歴（PC は左の列、携帯は左から出るシート）と題名の書き換え ----
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyCollapsed, setHistoryCollapsed] = useState(readHistoryCollapsed);
  const [renamingTitle, setRenamingTitle] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const composerComposing = useRef(false);
  const setHistoryCollapsedSaved = (next: boolean) => {
    setHistoryCollapsed(next);
    try {
      localStorage.setItem(LS_HISTORY, next ? "min" : "full");
    } catch { /* 保存できなくても、この場の開閉は効く */ }
  };
  const toggleHistory = () => {
    if (window.matchMedia("(min-width: 1024px)").matches) setHistoryCollapsedSaved(!historyCollapsed);
    else setHistoryOpen(true);
  };
  useEffect(() => {
    const query = window.matchMedia("(min-width: 1024px)");
    const onChange = () => query.matches && setHistoryOpen(false);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  /* 入力欄は中身に合わせて伸びる（上限まで。超えたら中をスクロール）。 */
  const resizeComposer = (element: HTMLTextAreaElement) => {
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  };
  useEffect(() => {
    const element = composerRef.current;
    // iOS の候補表示中は入力欄の位置を動かさない。
    if (element && !composerComposing.current) resizeComposer(element);
  }, [input]);
  const pickListed = (conversation: ConversationSummary) => {
    const place = placeOf(conversation);
    if (place === machine) return void pickConversation(conversation.id);
    setHistoryOpen(false);
    navigate(place.link(`/assistant?conversation=${encodeURIComponent(conversation.id)}`));
  };
  const pickConversation = async (id: string) => {
    setHistoryOpen(false);
    if (id === convIdRef.current && !privacyPending) return;
    try {
      await openConversation(id);
    } catch (e) {
      show(e instanceof Error ? e.message : "会話を開けませんでした", "error");
      qc.invalidateQueries({ queryKey: ["chat-conversations"] });
    }
  };

  const makeSecret = async () => {
    // まだ作られていない新しい会話は、「秘密の会話として始める」と同じ状態にする（送るとき confidential:true で作る）
    if (!convId) { setNewSecret(true); show("秘密の会話として始めます"); return; }
    if (privacyPending || lockBusy) return;
    setLockBusy(true);
    try {
      await api(`/chat/conversations/${convId}/confidential`, { method: "POST" });
      if (convIdRef.current !== convId) return;
      rememberConversationLock(convId, true);
      wsRef.current?.close();
      // 止めた生成と「秘密にしました」の一言を読み直す
      const data = await api<{ conversation: ConversationSummary; messages: PersistMsg[] }>(`/chat/conversations/${convId}/messages`);
      if (convIdRef.current !== convId) return;
      setMessages(data.messages.map((message) => restoreMessage(machine, convId, message)));
      setBusy(false);
      qc.invalidateQueries({ queryKey: ["chat-conversations"] });
      show("この会話を秘密にしました");
    } catch (e) {
      if (convIdRef.current === convId) {
        setKnownPrivacyId("");
        setPrivacyLoadFailed(true);
      }
      show(e instanceof Error ? e.message : "鍵の状態を確認できませんでした", "error");
    } finally {
      setLockBusy(false);
    }
  };

  const convIdRef = useRef(convId);
  convIdRef.current = convId;
  useEffect(() => {      // ?ask= と ?project= を読んだら URL から消す（再読み込みで二重に入れない）。入力欄へ戻して送らずに待つ
    if (!askText && askProject === null) return;
    clearAskFromUrl();
    if (carried) window.history.replaceState({ ...window.history.state, usr: null }, "");
    if (askProject !== null) setModeChoice("code");
    window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 50);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 頼まれたプロジェクトは、一覧が届いてから選ぶ（消した・名前を変えた物は選ばない）
  const wantedProject = useRef(askProject);
  useEffect(() => {
    if (!wantedProject.current || !codeProjects) return;
    const name = wantedProject.current;
    wantedProject.current = null;
    if (convIdRef.current) return;
    if (codeProjects.projects.some((p) => p.name === name)) setCodeProject(name);
    else show(`プロジェクト「${name}」が見つかりません`, "error");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [codeProjects]);
  // 会話ごとの記憶の切り替え（この会話で記憶を使わない／この会話を記憶に残さない）。会話を作る前は手元に持ち、作った直後に送る
  const [memFlagsNew, setMemFlagsNew] = useState<MemoryFlags>(NO_MEMORY_FLAGS);
  const { data: memFlagsSaved } = useQuery({
    queryKey: ["memory-flags", convId],
    queryFn: () => hereApi<MemoryFlags>(`/memory/conversations/${convId}/flags`),
    enabled: here && !!convId,
  });
  const memFlags = convId ? (memFlagsSaved ?? NO_MEMORY_FLAGS) : memFlagsNew;
  const setMemFlag = async (key: keyof MemoryFlags, value: boolean) => {
    if (!convId) { setMemFlagsNew((prev) => ({ ...prev, [key]: value })); return; }
    try {
      const next = await hereApi<MemoryFlags>(`/memory/conversations/${convId}/flags`, { method: "PUT", json: { [key]: value } });
      qc.setQueryData(["memory-flags", convId], next);
    } catch (e) {
      show(e instanceof Error ? e.message : "切り替えられませんでした", "error");
    }
  };
  const ensureConversation = async (): Promise<string> => {
    if (convIdRef.current) return convIdRef.current;
    const c = await api<{ id: string }>("/chat/conversations", { method: "POST", json: { confidential: newSecret } });
    localStorage.setItem(machine.key(LS_CONV), c.id);
    convIdRef.current = c.id;
    if (memFlagsNew.no_use || memFlagsNew.no_save) {
      try {
        qc.setQueryData(["memory-flags", c.id], await hereApi<MemoryFlags>(`/memory/conversations/${c.id}/flags`, { method: "PUT", json: memFlagsNew }));
      } catch { /* 切り替えが届かなくても会話は始める（記憶の既定の動きになる） */ }
      setMemFlagsNew(NO_MEMORY_FLAGS);
    }
    setConvId(c.id);
    rememberConversationLock(c.id, newSecret);
    setKnownPrivacyId(c.id);
    setNewSecret(false);
    qc.invalidateQueries({ queryKey: ["chat-conversations"] });
    return c.id;
  };

  /** 📎添付アップロード。画像→保存（送信時にVLMへ）、文書/PDF→会話コレクションへ即RAG登録。 */
  // FileList は選択欄と連動していて、選択欄を空にすると中身も消える。呼ぶ側で File[] に写してから渡す。
  // 会話を作る間と、ファイルとファイルの間は、一覧にまだ「送信中」が無い。その間に送ると添付が抜けるので、始めから終わりまでを数える。
  const attachingRef = useRef(0);
  const attachFiles = async (files: (File | MachineFile)[]) => {
    if (attachingRef.current) {
      show("アップロードが終わってから追加してください", "error");
      return;
    }
    if (attachments.length + files.length > 8) {
      show(`添付は1回に8件までです。今回の${files.length}件は追加していません（残り${8 - attachments.length}件）。`, "error");
      return;
    }
    attachingRef.current += 1;
    try { await attachEach(files); } finally { attachingRef.current -= 1; }
  };
  const attachEach = async (files: (File | MachineFile)[]) => {
    if (privacyPending || lockBusy || files.length === 0) return;
    let cid: string;
    try {
      cid = await ensureConversation();
    } catch (e) {
      show(e instanceof Error ? e.message : "会話の作成に失敗しました", "error");
      return;
    }
    for (const [index, file] of files.entries()) {
      const tempId = `up-${Date.now()}-${index}-${file.name}`;
      const isImage = file.type.startsWith("image/");
      const isArchive = ARCHIVE_RE.test(file.name);
      if (isArchive && !opencodeAvailable) {
        show("圧縮ファイルは OpenCode で展開して使います（OpenCode が使えません）", "error");
        continue;
      }
      if (isArchive && file.size > ARCHIVE_MAX_BYTES) {
        // サーバーは受け取り終えてから断るので、送る前に止める（大きいものを送り切らない）
        show(`圧縮ファイルは ${ARCHIVE_MAX_BYTES / 2 ** 20} MiB 以内にしてください`, "error");
        continue;
      }
      if (!here && file.size > AWAY_MAX_BYTES) {
        show(`${machineName} の会話に添えられるのは 8 MiB までです。大きいファイルは、Files でプロジェクトへ入れてください`, "error");
        continue;
      }
      // 貼り付けた画像は名前が「image.png」だけになりがち。時刻で見分けられるようにする。
      const name = isImage && /^image\.\w+$/.test(file.name) ? `貼り付け ${new Date().toLocaleTimeString()}.${file.name.split(".").pop()}` : file.name;
      const preview = isImage && file instanceof File ? URL.createObjectURL(file) : undefined;
      setAttachments((prev) => [...prev, { id: tempId, name, kind: isImage ? "image" : isArchive ? "archive" : "document", status: "uploading", preview, progress: file instanceof File ? 0 : 1, size: file.size }]);
      try {
        const form = new FormData();
        if (file instanceof File) form.append("file", file, name);
        const response = !(file instanceof File)
          ? { ok: true, status: 201, body: await api(`/chat/conversations/${cid}/attachments/from-machine`, { method: "POST", json: { machine: file.machine, path: file.path } }) }
          : await machine.upload(`/chat/conversations/${cid}/attachments`, form, (ratio) => {
          setAttachments((prev) => prev.map((a) => (a.id === tempId ? { ...a, progress: ratio } : a)));
        });
        if (!response.ok) {
          const detail = (response.body as { detail?: string | { message?: string } } | null)?.detail;
          throw new Error((typeof detail === "string" ? detail : detail?.message) ?? `アップロード失敗 (${response.status})`);
        }
        const data = response.body as { kind: "image" | "document" | "archive"; id: string; name: string; chunks?: number; files?: number; note?: string };
        setAttachments((prev) => prev.filter((a) => a.id !== data.id).map((a) => (a.id === tempId ? { id: data.id, name: data.name, kind: data.kind, status: "ready", preview: a.preview ?? (data.kind === "image" ? attachmentUrl(machine, cid, data.id) : undefined), files: data.files } : a)));
        if (data.kind === "document") show(data.note || `「${data.name}」を会話の資料として登録しました（${data.chunks ?? 0}チャンク）`);
        if (data.kind === "archive") {
          // 圧縮ファイルは OpenCode がプロジェクトへ展開して使う（2026-11-18 利用者の依頼）
          // 固定している機能は変えない（自動なら、送るときに OpenCode へ回す）
          show(modeChoice === "auto" || modeChoice === "code"
            ? `「${data.name}」（${data.files ?? 0} ファイル）は、送ると OpenCode のプロジェクトへ展開します`
            : `「${data.name}」を展開するには、＋から OpenCode か自動判定を選んでください`);
        }
      } catch (e) {
        if (preview) URL.revokeObjectURL(preview);
        setAttachments((prev) => prev.filter((a) => a.id !== tempId));
        show(e instanceof Error ? e.message : "添付に失敗しました", "error");
      }
    }
  };

  const machineFile = useMachineFile((file) => void attachFiles([file]));

  // ---- 会話の分岐・編集・削除 ----
  const [editingId, setEditingId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Msg | null>(null);
  const [restoring, setRestoring] = useState<Msg | null>(null);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const pendingResend = useRef<string | null>(null);
  type ForkResult = { id: string; title: string; attachments: string[]; documents_copied: boolean; opencode_context_reset: boolean };
  const forkAt = async (messageId: string, include: boolean, vault = false, signal?: AbortSignal): Promise<ForkResult | null> => {
    if (!convIdRef.current || busy) return null;
    try {
      const fork = await api<ForkResult>(`/chat/conversations/${convIdRef.current}/fork`, {
        method: "POST", signal, json: vault ? { message_id: messageId, include, confidential: true } : { message_id: messageId, include },
      });
      qc.invalidateQueries({ queryKey: ["chat-conversations"] });
      // 分岐・編集して送り直しても、いまの選択を引き継ぐ（履歴が空の分岐でも固定が外れない）
      updateConversationPrefs(fork.id, { choice: returnChoiceRef.current ?? storedChoice, depth: researchDepth, papers, agent: codeAgent }, "*");
      const folder = { project: codeProject, name: codeNewName, path: codeFolderPath };
      if (!(await openConversation(fork.id))) {
        show("分岐した会話を開けませんでした。履歴から開いてください", "error");
        return null;
      }
      // 作業フォルダも引き継ぐ（履歴が空の分岐でも、編集して送り直せるように）
      setCodeProject(folder.project);
      setCodeNewName(folder.name);
      setCodeFolderPath(folder.path);
      if (fork.opencode_context_reset) show("分岐しました。OpenCode は新しいセッションで始まります（前のやり取りは引き継がれません）");
      return fork;
    } catch (e) {
      if (!signal?.aborted) show(e instanceof Error ? e.message : "分岐できませんでした", "error");
      return null;
    }
  };
  // 「守る資料を除外」の印は、最新の回答にだけ・件数がそれまでの回答より増えたときだけ出す（2026-11-29 利用者「しつこいので簡潔に」）
  const hiddenNoticeOn = (() => {
    const answers = messages.filter((m) => m.role === "assistant");
    const last = answers[answers.length - 1];
    if (!last?.protectedHidden) return null;
    return last.protectedHidden > Math.max(0, ...answers.slice(0, -1).map((m) => m.protectedHidden ?? 0)) ? last : null;
  })();
  // 金庫: いまの会話には鍵をかけず、ここまでを写した別の会話にだけ鍵をかけて移る（守る資料も使うため）
  const vaultFrom = [...messages].reverse().find((m) => m.messageId && !m.streaming)?.messageId ?? null;
  const openVault = async () => {
    const source = convIdRef.current;
    if (!vaultFrom || lockBusy || !source) return;
    setLockBusy(true);
    try {
      const fork = await forkAt(vaultFrom, true, true);
      // 移った先は上の帯（金庫の会話・元の会話へ）で分かるので、トーストは出さない（入力欄の鍵に重なっていた）
      if (fork) {
        rememberVaultSource(fork.id, source);
        setLockSheet(false);
      }
    } finally {
      setLockBusy(false);
    }
  };
  const onMessageAction = async (msg: Msg, action: MessageAction) => {
    if (action === "copy") {
      const ok = await writeClipboard(msg.content);
      show(ok ? "コピーしました" : "コピーできませんでした", ok ? undefined : "error");
      return;
    }
    if (!msg.messageId) return;
    if (action === "resume") {
      // 中断・止めた・失敗した OpenCode の回を、同じセッションの続きとして再開する
      if (busy) return;
      try {
        const cid = await ensureConversation();
        // 再起動で止まった回（確認待ち・上限）は、サーバーの resume-turn が OpenCode の続きからも、チャットの
        // 「依頼をもう一度」も引き受ける。後者は同じ返答の枠を作り直す（新しい回を足さない）
        const viaTurn = !!msg.autoResume || msg.answeredBy !== "code";
        const res = await api<{ assistant_message_id: string; user_message_id?: string; job_id?: string; reused?: boolean }>(
          viaTurn ? `/chat/conversations/${cid}/resume-turn` : `/chat/conversations/${cid}/opencode/resume`,
          { method: "POST", json: { message_id: msg.messageId } });
        setBusy(true);
        if (res.reused) {
          ownRepliesRef.current.add(res.assistant_message_id);
          setMessages((prev) => prev.map((m) => (m.messageId === msg.messageId
            ? { ...m, content: "", streaming: true, persistStatus: "generating", jobId: res.job_id ?? null,
                autoResume: { state: "resumed", manual: true, how: "rerun" } } : m)));
          await streamMessage(res.assistant_message_id);
          return;
        }
        // 再開した回は「続きから」を引っ込める（サーバーも resumed を覚える。二重に再開させない）
        setMessages((prev) => prev.map((m) => (m.messageId === msg.messageId ? { ...m, resumed: true } : m)));
        ownRepliesRef.current.add(res.assistant_message_id);
        append({ role: "assistant", content: "", streaming: true, messageId: res.assistant_message_id,
                 persistStatus: "generating", jobId: res.job_id ?? null, answeredBy: "code" });
        await streamMessage(res.assistant_message_id);
      } catch (e) {
        show(e instanceof Error ? e.message : "続きからを始められませんでした", "error");
      } finally {
        setBusy(false);
        qc.invalidateQueries({ queryKey: ["chat-conversations"] });
      }
      return;
    }
    if (action === "fork") {
      const fork = await forkAt(msg.messageId, true);
      if (fork && !fork.opencode_context_reset) show("ここから分岐しました（元の会話は履歴に残っています）");
    } else if (action === "edit") {
      setEditingId(msg.messageId);
    } else if (action === "delete") {
      setDeleting(msg);
    } else if (action === "restore") {
      setRestoring(msg);
    }
  };
  /** 「この時点に戻す」: コードは作業場の API、会話は分岐（両方は、コードが戻せてから分岐する）。 */
  const confirmRestore = async (choice: RestoreChoice) => {
    const target = restoring;
    if (!target?.messageId || !target.checkpoint) return;
    setRestoreBusy(true);
    try {
      if (choice !== "chat") {
        await restoreCode(machine, target.checkpoint.workspace, target.checkpoint.sha);
        qc.invalidateQueries({ queryKey: ["workspace-changes", target.checkpoint.workspace] });
        qc.invalidateQueries({ queryKey: ["workspace-checkpoints", target.checkpoint.workspace] });
        show("コードを戻しました。戻す前の状態も保存してあります");
      }
      if (choice !== "code") await forkAt(target.messageId, true);
      setRestoring(null);
    } catch (e) {
      show(e instanceof Error ? e.message : "戻せませんでした", "error");
    } finally {
      setRestoreBusy(false);
    }
  };
  const resendEdited = async (messageId: string, text: string, signal: AbortSignal) => {
    const fork = await forkAt(messageId, false, false, signal);
    if (!fork) return;
    setEditingId(null);
    // 書き直した発言に付いていた画像は、分岐先に写してあるので送り直しに載せる
    if (fork.attachments.length) {
      setAttachments(fork.attachments.map((id) => ({ id, name: id, kind: "image" as const, status: "ready" as const, preview: attachmentUrl(machine, fork.id, id) })));
    }
    // 分岐した会話の表示が整ってから送る（次の描画で会話 ID が新しい方になる）
    pendingResend.current = text;
  };
  useEffect(() => {
    const text = pendingResend.current;
    if (!text || busy) return;
    pendingResend.current = null;
    void send(text);
  });
  const confirmDelete = async () => {
    const target = deleting;
    setDeleting(null);
    if (!target?.messageId || !convIdRef.current) return;
    try {
      await api(`/chat/conversations/${convIdRef.current}/messages/${target.messageId}`, { method: "DELETE" });
      setMessages((prev) => {
        const index = prev.findIndex((m) => m.messageId === target.messageId);
        if (index < 0) return prev;
        let end = index + 1;
        if (target.role === "user") while (end < prev.length && prev[end].role !== "user") end += 1;
        return [...prev.slice(0, index), ...prev.slice(end)];
      });
      show("削除しました");
    } catch (e) {
      show(e instanceof Error ? e.message : "削除できませんでした", "error");
    }
  };

  // ---- OpenCode: 権限モード・許可への返答・停止 ----
  const { data: permissionModeData } = useQuery({
    queryKey: ["opencode-permission-mode"],
    queryFn: () => api<{ mode: PermissionMode }>("/chat/opencode/permission-mode"),
    staleTime: 60_000,
  });
  const permissionMode: PermissionMode = permissionModeData?.mode ?? "auto";
  // 更新・再起動で中断した回を自動で再開するか（利用者ごとの既定。サーバーに保存する。既定は入）
  const { data: autoResumeData } = useQuery({
    queryKey: ["chat-auto-resume"],
    queryFn: () => api<{ enabled: boolean }>("/chat/auto-resume"),
    staleTime: 60_000,
  });
  const autoResumeOn = autoResumeData?.enabled ?? true;
  const changeAutoResume = async (enabled: boolean) => {
    qc.setQueryData(["chat-auto-resume"], { enabled });
    try {
      await api("/chat/auto-resume", { method: "PUT", json: { enabled } });
    } catch (e) {
      show(e instanceof Error ? e.message : "保存できませんでした", "error");
      await qc.invalidateQueries({ queryKey: ["chat-auto-resume"] });
    }
  };
  const canChangePermissionMode = here && can("settings.manage");   // 相手の設定は、その機械の画面で変える
  const permissionChainRef = useRef<Promise<void>>(Promise.resolve());
  const changePermissionMode = async (mode: PermissionMode) => {
    if (!canChangePermissionMode || mode === permissionMode) return;
    // 先に画面を変える（返事を待つと、Shift+Tab を続けて押したときに古い状態から数えて同じ所へ戻っていた）
    qc.setQueryData(["opencode-permission-mode"], { mode });
    // 送るのは 1 つずつ順に（続けて押すと、先に押した方が後で届いてサーバーと画面が食い違っていた。レビュー指摘）
    const run = permissionChainRef.current.then(async () => {
      try {
        await api("/chat/opencode/permission-mode", { method: "PUT", json: { mode } });
        show(`権限: ${PERMISSION_MODES.find((m) => m.id === mode)?.label}（次の操作から）`);
      } catch (e) {
        show(e instanceof Error ? e.message : "権限モードを変えられませんでした", "error");
        // 失敗したらサーバーの値に合わせ直す（手元の古い値へ戻さない）
        await qc.invalidateQueries({ queryKey: ["opencode-permission-mode"] });
      }
    });
    permissionChainRef.current = run;
    await run;
  };
  // OpenCode のエージェント: ビルド（作る・直す）／プラン（計画だけ。ファイルも状態も変えない）。
  // 2026-11-18 利用者「プランの切り替えを追加し、プランの際はビルドモードではないことが明確にわかること」
  const planFromCycleRef = useRef(false);
  // 「調べて OpenCode に渡す」は 1 回だけ調査にして、送ったら元の選択へ戻す
  const returnChoiceRef = useRef<AssistantModeChoice | null>(null);
  const rememberPrefs = (next: Partial<ConversationPrefs>) => {
    const seen = [...messages].reverse().find((m) => m.role === "user" && m.messageId)?.messageId;
    if (convIdRef.current) updateConversationPrefs(convIdRef.current, next, seen);
  };
  /** 調査の深さと「論文だけ」は、いつも一緒に覚える（片方だけだと、前の版の記録と区別できない） */
  const chooseResearch = (depth: ResearchDepth, papersOnly: boolean) => {
    setResearchDepth(depth);
    setPapers(papersOnly);
    rememberPrefs({ depth, papers: papersOnly });
  };
  const finishOneShot = () => {
    if (!returnChoiceRef.current) return;
    setModeChoice(returnChoiceRef.current);
    returnChoiceRef.current = null;
  };
  const chooseMode = (choice: AssistantModeChoice) => {
    returnChoiceRef.current = null;
    setModeChoice(choice);
    rememberPrefs({ choice });
  };
  const changeCodeAgent = (agent: "build" | "plan") => {
    if (agent === codeAgent) return;
    setCodeAgent(agent);
    rememberPrefs({ agent });
    show(agent === "plan" ? "プラン: 計画だけを立てます（ファイルは変えません）" : "ビルド: 作る・直すに戻しました");
  };
  // Shift+Tab と札: Auto → 確認 → プラン → Auto（Claude Code と同じ並び）。権限を変えられない人はビルド ⇄ プラン
  const cyclePermissionMode = () => {
    if (codeAgent === "plan") {
      changeCodeAgent("build");
      // Shift+Tab で 確認 → プラン と来たときだけ Auto へ進む（＋から入ったプランを出ても権限は変えない）
      if (canChangePermissionMode && planFromCycleRef.current) void changePermissionMode(PERMISSION_MODES[0].id);
      planFromCycleRef.current = false;
      return;
    }
    const index = PERMISSION_MODES.findIndex((m) => m.id === permissionMode);
    if (!canChangePermissionMode || index === PERMISSION_MODES.length - 1) {
      planFromCycleRef.current = canChangePermissionMode;
      changeCodeAgent("plan");
      return;
    }
    void changePermissionMode(PERMISSION_MODES[index + 1].id);
  };
  const answerPermission = async (messageId: string, requestId: string, decision: "once" | "always" | "reject") => {
    if (!convId) return;
    try {
      await api(`/chat/conversations/${convId}/opencode/permission`, {
        method: "POST", json: { message_id: messageId, request_id: requestId, decision },
      });
      setMessages((prev) => prev.map((m) => (m.messageId === messageId
        ? { ...m, permissions: (m.permissions ?? []).map((p) => (p.id === requestId ? { ...p, status: decision } : p)) }
        : m)));
    } catch (e) {
      show(e instanceof Error ? e.message : "許可を伝えられませんでした", "error");
    }
  };
  const runningJob = messages.find((m) => m.streaming && m.jobId)?.jobId ?? null;
  const stopRunning = async () => {
    if (!runningJob) return;
    // 生成中から読み上げているので、生成を止めたら読み上げも止める（2026-11-20 本番「止めたのに鳴り続けた」）
    tts.stop();
    try {
      await api(`/jobs/${encodeURIComponent(runningJob)}/cancel`, { method: "POST" });
      show("止めています…");
    } catch (e) {
      show(e instanceof Error ? e.message : "止められませんでした", "error");
    }
  };

  /** deep: 報告を作る調査として送る（自動の判定を通さない）。調べ直し・計画の確認の返事で、深さ・形・直した前提を付ける */
  const send = async (providedText?: string, agentOverride?: "build" | "plan", modeOverride?: AssistantModeChoice,
    deep?: { level?: ResearchLevelId; shape?: ResearchShapeId; assumptions?: string[] }) => {
    if (privacyPending || lockBusy) return;
    if (talkRef.current === "off") tts.stop();   // 次を送ったら前の読み上げは止める（利用者の操作のときだけ）
    const agent = agentOverride ?? codeAgent;
    // 「このプランで作る」は OpenCode に決め打ちで送る（機能をチャットなどに変えていても）
    const choice = modeOverride ?? modeChoice;
    if (secret && (choice === "gen" || choice === "run")) {
      show("秘密の会話ではワークフローを作成・実行できません", "error");
      return;
    }
    const readyImages = attachments.filter((a) => a.kind === "image" && a.status === "ready");
    const readyArchives = attachments.filter((a) => a.kind === "archive" && a.status === "ready");
    const readyDocuments = attachments.filter((a) => a.kind === "document" && a.status === "ready");
    const selectedDocuments = readyDocuments.map((a) => a.id);
    const selectedMedia = [...readyImages.map((a) => a.id), ...selectedDocuments];
    const selectedCodeAttachments = [...readyArchives.map((a) => a.id), ...selectedMedia];
    if (attachingRef.current > 0 || attachments.some((a) => a.status === "uploading")) {
      show("添付のアップロードが終わってから送信してください", "error");
      return;
    }
    const text = (providedText ?? input).trim()
      || (readyArchives.length > 0 ? ARCHIVE_ONLY_PROMPT : readyImages.length > 0 ? IMAGE_ONLY_PROMPT : readyDocuments.length > 0 ? DOCUMENT_ONLY_PROMPT : "");
    if (!text) return;
    // 画像は OpenCode に渡せない（VLM のチャットで見る）。画像があるときは会話の流れで OpenCode へ回さない
    const decision = detectAssistantMode(text, workflows ?? [], canFlow, opencodeAvailable,
      readyImages.length > 0 ? {} : conversationContext);
    const planInOpenCode = !secret && agent === "plan" && opencodeAvailable;
    // OpenCode を手で選んでいても、「調べて反映して」なら先に調べる
    let researchFirst = choice === "auto" ? Boolean(decision.research)
      : choice === "code" ? wantsResearch(text) : false;
    const papersOnly = choice === "investigate" && papers && !secret;
    let selectedMode: Mode = choice === "auto" ? (secret ? "chat" : decision.mode)
      : choice === "investigate" ? researchMode(researchDepth, papersOnly, decision.mode) : choice;
    // プラン中の調査は、調べた結果をもとに OpenCode が計画する（2026-11-18 利用者の依頼）。
    // 調査を選んでいる・自動で調査と判定した → 先に調べて OpenCode のプランへ。自動のチャット → OpenCode のプランへ
    if (planInOpenCode && (SEARCH_MODES.includes(selectedMode) || (choice === "auto" && selectedMode === "chat"))) {
      researchFirst = SEARCH_MODES.includes(selectedMode);
      selectedMode = "code";
    } else if (planInOpenCode && choice === "code" && SEARCH_MODES.includes(decision.mode)) researchFirst = true;
    if (deep) { selectedMode = "deep"; researchFirst = false; }
    const teamDraft = !deep && draftsTeam(choice);
    if (teamDraft) { selectedMode = "chat"; researchFirst = false; }
    // 空は「指定なし」: 深さはサーバーが問いから決め、形は自動（確認待ちの計画への返事では、計画の深さ・形のまま）
    const researchFields = { level: deep ? deep.level ?? "" : choice === "investigate" && researchDepth !== "auto" ? researchDepth : "",
      shape: deep?.shape ?? (researchShape === "auto" ? "" : researchShape), deep_assumptions: deep?.assumptions ?? [],
      deep_sources: papersOnly ? ["academic"] : deepSources };
    const codeDepth = papersOnly ? "academic" : choice === "investigate" && researchDepth === "quick" ? "web" : "auto";   // OpenCode に渡す前の調べ先
    let selectedPlan: AssistantPlan | undefined;
    let routedSecretId: string | undefined;
    const selectedRunTarget = runTarget || decision.workflowId || "";
    if (selectedMode === "run" && selectedRunTarget === "") {
      show("実行するワークフローを選択してください", "error");
      return;
    }
    const workspace = selectedWorkspace(codeProject, workspaces);
    const isWorkspaceValue = codeProject.startsWith(WS_PREFIX) || codeProject === WS_NEW;
    const codeProjectName = codeProject === "__new__" ? codeNewName.trim() : codeProject === "__folder__" || isWorkspaceValue ? "" : codeProject;
    // 作業場は作業ツリーのパスで送る（サーバーが箱の中で OpenCode を動かす。持ち主だけ）
    const codeFolder = workspace ? workspace.repo_path : codeProject === "__folder__" ? codeFolderPath.trim() : "";
    if (selectedMode === "code" && newHere && sleepingPlace) {
      show(`${sleepingPlace.name} は、まだ起きていません。「起こして作る」を押してください`, "error");
      return;
    }
    if (selectedMode === "code" && codeOnlyAway) {
      show(`${machineName} では OpenCode を使えません。作る場所か、プロジェクトを選んでください`, "error");
      return;
    }
    if (selectedMode === "code" && codeProject === WS_NEW) {
      show("作業場を作ってから送ってください（「作る」を押します）", "error");
      return;
    }
    if (selectedMode === "code" && codeProject.startsWith(WS_PREFIX) && !workspace) {
      show("この作業場は見つかりません。選び直してください", "error");
      return;
    }
    if (readyArchives.length > 0 && selectedMode !== "code") {
      show("圧縮ファイルは OpenCode で展開して使います。＋から OpenCode を選んでください", "error");
      return;
    }
    // この会話に OpenCode の回答があれば、空でもサーバーが最後のプロジェクトで続ける
    if (teamDraft && (isWorkspaceValue || (!codeProjectName && !codeFolder)) && !messages.some((m) => m.projectPath)) {
      show("チームが仕事をする作業場所（プロジェクト）を、入力欄の上で選んでから送ってください", "error");
      return;
    }
    const thinks = selectedMode === "code" ? codeEffective || activeModel : activeModel;
    if (own !== null && choices && (!here || thinks === "auto") && !findChoice(choices, thinks)) {
      show(choices.groups.some((group) => group.models.length) ? "使う AI を選んでください" : `${machineName} から使える AI がありません`, "error");
      return;
    }
    // 発言に記録するのは利用者の選択（1 回だけの調査や「このプランで作る」の送り先ではない）
    const sentPrefs = { mode_choice: secret ? choice : returnChoiceRef.current ?? storedChoice, research_depth: researchDepth, research_papers: papers, agent_choice: agent,
      // 会話のモデルの選び方（会話に残し、モードを切り替えても同じモデルで続ける）
      model_choice: modelExplicit ? activeModel : "", code_model: codeEffective, model_explicit: modelExplicit };
    const teamFields = teamDraft ? { code_team: true, code_project: codeProjectName, code_project_path: codeFolder } : {};
    if (busy) {
      // 生成中は送信待ちへ（サーバーが持ち、回答が終わったら送る。2026-11-18 利用者の依頼）
      if (selectedMode === "gen" || selectedMode === "run") {
        show("ワークフローの作成・実行は、いまの回答が終わってから送ってください", "error");
        return;
      }
      const cid = await ensureConversation();
      // サーバーでまだ生成が始まっていない（自動判定中・ワークフロー）なら、すぐには送らせない。前の発言が
      // 終わったときに送る（先に送られて順番が入れ替わっていた。レビュー指摘）
      const hold = !messages.some((m) => m.role === "assistant" && m.streaming && m.messageId);
      if (hold) deferredQueueRef.current = true;
      const json = selectedMode === "code"
        ? { content: text, mode: "code", base_url: activeBase, model: activeModel, code_project: codeProjectName, code_project_path: codeFolder,
          attachments: selectedCodeAttachments, code_research: researchFirst, code_research_depth: codeDepth, code_agent: agent, code_team: teamMode, ...sentPrefs }
        : { content: text, mode: deep ? "deep" : choice === "auto" && !teamDraft ? "auto" : selectedMode, base_url: activeBase, model: activeModel, engine,
          searxng_url: searxngUrl, attachments: selectedMedia, ...researchFields, deep_conversation_materials: deepHistoryFor === (convId || ""), voice_style: talkRef.current !== "off" ? voiceStyle() : "",
          code_project_path: deepSources.includes("local_code") ? deepProjectPath : "", ...sentPrefs, ...teamFields };
      try {
        await api(`/chat/conversations/${cid}/queue`, { method: "POST", json: { ...json, hold } });
        if (choice === "investigate") finishOneShot();
        setDeepHistoryFor(null);
        setInput("");
        setAttachments([]);
      } catch (e) {
        show(e instanceof Error ? e.message : "送信待ちに入れられませんでした", "error");
      } finally {
        void refetchQueue();
      }
      return;
    }
    setInput("");
    setBusy(true);
    setGenStats(null);
    let buildContinues = false;
    const userMsg: Msg = { role: "user", content: text, images: readyImages.map((a) => a.preview ?? "").filter(Boolean),
      documents: readyDocuments.map((a) => a.name),
      archives: readyArchives.map((a) => a.name) };
    append(userMsg);
    try {
      const investigateAuto = choice === "investigate" && researchDepth === "auto" && selectedMode !== "code";
      if (!deep && !teamDraft && ((choice === "auto" && selectedMode !== "gen" && selectedMode !== "run" && selectedMode !== "code") || investigateAuto)) {
        setRouting(true);
        // 新しい鍵つき会話も、機密状態をサーバーが確認できる ID を先に作る。
        if (secret) routedSecretId = await ensureConversation();
        const routingConversation = routedSecretId ?? convIdRef.current ?? "";
        selectedPlan = await api<AssistantPlan>("/chat/route", {
          method: "POST", json: { content: text, base_url: activeBase, model: activeModel, conversation_id: routingConversation, attachments: selectedDocuments },
        });
        setRouting(false);
        const routed = investigateAuto ? researchMode("auto", papersOnly, selectedPlan.mode) : "deep";
        if (routed !== "deep" && routed !== selectedPlan.mode) {
          // 「調査」を選んだのに対話と判定されたら、少なくとも Web を調べる。「論文だけ」なら論文を調べる
          selectedMode = routed;
          selectedPlan = undefined;
        } else {
          selectedMode = selectedPlan.mode;
          setResolvedDecision(selectedPlan);
        }
      }
      if (selectedMode === "chat" || selectedMode === "web" || selectedMode === "academic" || selectedMode === "deep" || selectedMode === "research") {
        // 全て永続パス: サーバー側ジョブで検索/生成し DB 保存。ブラウザを閉じても継続・復元できる。
        if (routedSecretId && convIdRef.current !== routedSecretId) {
          throw new Error("会話が切り替わりました。もう一度送ってください");
        }
        const cid = routedSecretId ?? await ensureConversation();
        const res = await api<{ assistant_message_id: string; user_message_id?: string }>(`/chat/conversations/${cid}/send`, {
          method: "POST",
          json: {
            content: text, mode: selectedMode, plan: selectedPlan, base_url: activeBase, model: activeModel,
            engine, searxng_url: searxngUrl, attachments: selectedMedia, ...researchFields,
            deep_conversation_materials: deepHistoryFor === (convId || ""), voice_style: talkRef.current !== "off" ? voiceStyle() : "",
            code_project_path: deepSources.includes("local_code") ? deepProjectPath : "",
            // 自動で OpenCode に任せるときの作業フォルダ（既存のプロジェクトを選んでいるときだけ。新しくは作らない）
            code_project: codeProject !== "__new__" && codeProject !== "__folder__" && !codeProject.startsWith(WS_PREFIX) && codeProject !== WS_NEW ? codeProject : "",
            ...sentPrefs, ...teamFields,
          },
        });
        if (choice === "investigate") finishOneShot();
        setDeepHistoryFor(null);
        setAttachments([]);
        if (teamDraft) {
          setResolvedDecision(null);
          qc.invalidateQueries({ queryKey: ["opencode-projects"] });
          if (codeProject === "__new__" && codeProjectName) { setCodeProject(codeProjectName); setCodeNewName(""); }
        }
        qc.invalidateQueries({ queryKey: ["chat-conversations"] });   // 話し始めたらすぐ題名を出す
        if (res.user_message_id) {
          updateConversationPrefs(cid, {}, res.user_message_id);   // この送信より後の選択を正とする
          setMessages((prev) => prev.map((m) => (m === userMsg ? { ...m, messageId: res.user_message_id } : m)));
        }
        const hint =
          selectedMode === "deep" || selectedMode === "research" ? "🔬 調べて報告を作っています...（サーバー側で継続）" :
          selectedMode === "web" || selectedMode === "academic" ? "🔎 検索中...（サーバー側で継続）" : "";
        ownRepliesRef.current.add(res.assistant_message_id);
        append({ role: "assistant", content: "", placeholder: hint, answeredBy: selectedMode, streaming: true, messageId: res.assistant_message_id, persistStatus: "generating" });
        await streamMessage(res.assistant_message_id);
      } else if (selectedMode === "code") {
        // OpenCodeチャット実行: TUIへ遷移せず、サーバー側でheadless実行して
        // 進捗・結果をこのチャットへストリームする（Codex/Claude風）。
        // 同じ会話では前回のopencodeセッションを自動継続する。
        const cid = await ensureConversation();
        const res = await api<{ assistant_message_id: string; job_id?: string; user_message_id?: string; code_project?: string }>(`/chat/conversations/${cid}/send`, {
          method: "POST",
          json: { content: text, mode: "code", base_url: activeBase, model: activeModel, code_project: codeProjectName, code_project_path: codeFolder,
            // 画像は OpenCode の発言に添付する（OpenCode のモデルが画像を読めなければサーバーが 422 で知らせる）
            attachments: selectedCodeAttachments, code_research: researchFirst, code_research_depth: codeDepth, code_agent: agent, code_team: teamMode, ...sentPrefs },
        });
        setAttachments((prev) => prev.filter((a) => !selectedCodeAttachments.includes(a.id)));
        if (choice === "investigate") finishOneShot();
        setDeepHistoryFor(null);
        setResolvedDecision(null);
        qc.invalidateQueries({ queryKey: ["opencode-projects"] });
        qc.invalidateQueries({ queryKey: ["chat-conversations"] });
        // 新規作成したプロジェクトを以後の既定として維持する（機能の選択は変えない）
        const madeName = codeProjectName || (!codeFolder && res.code_project) || "";     // 名前を付けずに頼むと、サーバーが付ける
        if (codeProject === "__new__" && madeName) {
          setCodeProject(madeName);
          setCodeNewName("");
        }
        // 次の回も、この回と同じモデルで続ける（プロジェクトの前のモデル・Models の既定で始めたとき）
        if (!codeModel && !modelSettled && codeEffective && codeEffective !== model) setCodeModel(codeEffective);
        if (res.user_message_id) {
          updateConversationPrefs(cid, {}, res.user_message_id);   // この送信より後の選択を正とする
          setMessages((prev) => prev.map((m) => (m === userMsg ? { ...m, messageId: res.user_message_id } : m)));
        }
        ownRepliesRef.current.add(res.assistant_message_id);
        append({ role: "assistant", content: "", streaming: true, messageId: res.assistant_message_id,
          persistStatus: "generating", jobId: res.job_id ?? null, answeredBy: "code", agent,
          projectPath: madeName && codeProjects ? `${codeProjects.root.replace(/\/+$/, "")}/${madeName}` : undefined });
        await streamMessage(res.assistant_message_id);
        qc.invalidateQueries({ queryKey: ["opencode-projects"] });     // この回で使ったモデルを、次の初めの値にする
      } else if (selectedMode === "gen") {
        // 利用者の追補指定により、自動判定した生成は確認を挟まず、そのまま
        // サーバージョブで生成・登録・動作確認・自動修正へ進める。
        buildContinues = true;
        window.setTimeout(() => autoBuild({
          name: "", definition: { nodes: [], edges: [] }, valid: false,
          warnings: [], goal: text,
        }, false), 0);
      } else if (selectedMode === "run") {
        const wf = workflows?.find((w) => w.id === selectedRunTarget);
        append({ role: "assistant", content: `▶ 「${wf?.name ?? selectedRunTarget}」を実行中...`, kind: "run", streaming: true });
        const { execution_id } = await hereApi<{ execution_id: number }>(`/workflow-runner/${selectedRunTarget}/runs`, {
          method: "POST",
          json: { input: { message: text } },
        });
        const result = await pollExecution(execution_id);
        patchLast((m) => ({ ...m, content: result, streaming: false }));
      }
    } catch (e) {
      const message = e instanceof Error ? e.message : "エラーが発生しました";
      // 回答の枠を作る前に断られた（OpenCode のモデルが画像を読めない等）: 送れていない発言を取り下げて入力へ戻し、
      // 理由を出す（以前は最後の発言が利用者のものだと何も出ず、送れたように見えた）
      if (messagesRef.current[messagesRef.current.length - 1] === userMsg) {
        setMessages((prev) => prev.filter((m) => m !== userMsg));
        setInput((prev) => prev || text);
        show(message, "error");
      } else {
        patchLast((m) => (m.role === "assistant" ? { ...m, content: `⚠️ ${message}`, streaming: false } : m));
      }
    } finally {
      setRouting(false);
      if (!buildContinues) setBusy(false);
      // 題名（最初の発言から付く）と並び順（更新日時）を履歴へ反映する。内容から作る題名は回答の少し後に届く
      qc.invalidateQueries({ queryKey: ["chat-conversations"] });
      for (const wait of [12_000, 30_000, 75_000]) {
        window.setTimeout(() => qc.invalidateQueries({ queryKey: ["chat-conversations"] }), wait);
      }
    }
  };

  // 音声入力: 話の区切りごとに入力欄へ足す（送信はしない）。✕ で取り消すと、始めた時の文に戻す
  // 会話モードの間は入力欄ではなく、その回の発言（turnRef）へ足す
  const voiceBaseRef = useRef("");
  const joinSpoken = (prev: string, text: string) =>
    prev + (prev && /[A-Za-z0-9.,!?]$/.test(prev) && /^[A-Za-z0-9]/.test(text) ? " " : "") + text;
  // 入力フィルター（Models の TTS / ASR）のうち、マイク側の設定。読めなければ既定
  const { data: speechSettings } = useQuery({ queryKey: ["speech-engines"], queryFn: getSpeechEngines, staleTime: 60_000 });
  const micFilter = speechSettings?.selected.input_filter;
  const turnEndMs = micFilter?.turn_end_ms ?? TALK_TURN_END_MS;
  const turnEndRef = useRef(turnEndMs);
  turnEndRef.current = turnEndMs;
  const asr = useAssistantAsr({
    options: { micSensitivity: micFilter?.mic_sensitivity, browserProcessing: micFilter?.browser_processing },
    onText: (text) => {
      if (talkRef.current !== "off") turnRef.current = joinSpoken(turnRef.current, text);
      else setInput((prev) => joinSpoken(prev, text));
    },
    onError: (message) => show(message, "error"),
  });

  // ---- TTS 返答と会話モード（2026-11-19 利用者の依頼） ----
  // TTS 返答: 回答が終わったら主要な文言を声で読む（コード・表・URL・出典は読まない）。端末ごとに覚える
  // 会話モード: 話して黙る（TALK_TURN_END_MS）と送信 → 回答を読む → また聞く、を停止まで続ける。
  //   回答待ち・読み上げの間はマイクを止める（自分の声を拾って送らない）
  const tts = useAssistantTts({ onError: (message) => show(message, "error") });
  const [ttsReply, setTtsReply] = useState(() => { try { return localStorage.getItem(LS_TTS_REPLY) === "1"; } catch { return false; } });
  const ttsReplyRef = useRef(ttsReply);
  ttsReplyRef.current = ttsReply;
  const [talk, setTalk] = useState<TalkPhase>("off");
  const talkRef = useRef<TalkPhase>("off");
  // 読み上げ・音声入力・会話モードの間は画面を消さない（iPhone は消えると止まる。設定 → 操作性）
  const keepAwake = useUxPrefs((s) => s.keepAwake);
  useWakeLock(keepAwake && (tts.speaking || asr.active || talk !== "off"));
  const turnRef = useRef("");
  const replyStartedRef = useRef(false);
  const lastSpokenRef = useRef<string | undefined>(undefined);
  const setTalkPhase = (next: TalkPhase) => { talkRef.current = next; setTalk(next); };
  const setReadAloud = (next: boolean) => {
    ttsReplyRef.current = next;
    setTtsReply(next);
    try { localStorage.setItem(LS_TTS_REPLY, next ? "1" : "0"); } catch { /* 保存できなくても今は使える */ }
  };
  const toggleTtsReply = () => {
    const next = !ttsReply;
    if (next) tts.unlock(); else tts.stop();
    setReadAloud(next);
  };
  // 開き直したとき（読み上げは入ったまま）、iPhone は操作の中で一度鳴らすまで声を出せない。最初の操作で鳴らしておく
  useEffect(() => {
    const prime = () => { if (ttsReplyRef.current) tts.unlock(); };
    window.addEventListener("pointerdown", prime, { capture: true, once: true });
    window.addEventListener("keydown", prime, { capture: true, once: true });
    return () => {
      window.removeEventListener("pointerdown", prime, { capture: true });
      window.removeEventListener("keydown", prime, { capture: true });
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const startTalk = () => {
    if (talkRef.current !== "off" || asr.active) return;
    tts.unlock();   // 操作の中で一度鳴らす（iPhone で後から読み上げられるように）
    if (!ttsReplyRef.current) setReadAloud(true);   // 会話は声で返すのが既定
    turnRef.current = "";
    setTalkPhase("starting");
    void asr.start();
  };
  const stopTalk = () => {
    setTalkPhase("off");
    turnRef.current = "";
    tts.stop();
    asr.cancel();
  };
  const speakThenListen = async (reply: string, id?: string) => {
    // 会話モードでも読み上げは右下のボタンで切り替えられる（切っていれば文字だけで返す）。
    // 生成中から読み始めていれば（tts.feed）、それを読み終えるまで待つ
    if (ttsReplyRef.current && reply.trim()) {
      setTalkPhase("speaking");
      if (id) await tts.finished(id);
      else await tts.speak(reply);
    }
    if (talkRef.current === "off") return;
    asr.resume();
    setTalkPhase("listening");
  };
  const startVoice = () => {
    voiceBaseRef.current = input;
    void asr.start();
  };
  const cancelVoice = () => {
    asr.cancel();
    setInput(voiceBaseRef.current);
  };

  const sendRef = useRef(send);
  sendRef.current = send;
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  // 会話モード: マイクの準備ができたら聞き始める。マイクが止まったら（60 分・失敗）会話も終える
  useEffect(() => {
    if (talk === "starting" && asr.phase === "listening") setTalkPhase("listening");
    else if (talk !== "off" && (asr.phase === "error" || (talk !== "starting" && asr.phase === "idle"))) stopTalk();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asr.phase, talk]);
  // 会話モード: 話し終わり（文字にし終えて、黙って TALK_TURN_END_MS）を見て送る
  useEffect(() => {
    if (talk !== "listening") return;
    const timer = window.setInterval(() => {
      const text = turnRef.current.trim();
      if (!text || !asr.settled() || asr.quietMs() < turnEndRef.current) return;
      turnRef.current = "";
      asr.pause();
      replyStartedRef.current = false;
      setTalkPhase("thinking");
      void sendRef.current(text).finally(() => {
        // 送れなかった（入力の検査で止まった等）: 回答は来ないので、また聞く
        if (talkRef.current === "thinking" && !replyStartedRef.current) {
          asr.resume();
          setTalkPhase("listening");
        }
      });
    }, 200);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [talk]);
  // 回答が流れ終わったら読む（会話モードは読み終えてから聞き直す）。
  // 「生成中かどうか（busy）」の切り替わりでは判定しない: 回答の直後に送信待ちの確認が同じ回答を購読し直すと busy が
  // 一瞬立ち、始まった読み上げを止めていた（2026-11-20 本番「読み上げが行われるときと行われないときがある」。
  // 読まれなかった 4 回はどれも 1 つの回答に接続が 3〜4 回）。回答ごとに「流れていた → 終わった」を見て 1 回だけ読む。
  const streamingSeenRef = useRef(new Set<string>());
  const ownRepliesRef = useRef(new Set<string>());   // このタブから送って始まった回答
  useEffect(() => {
    for (const message of messages) {
      if (message.role !== "assistant" || !message.messageId) continue;
      if (message.streaming) {
        streamingSeenRef.current.add(message.messageId);
        if (talkRef.current === "thinking") replyStartedRef.current = true;
        // 生成中から読み始める（文の終わりまで流れてきた分を順に）。2026-11-20 利用者「生成し終えるまで再生されず
        // テンポが悪い」。読むのは会話モードか読み上げを入れているときで、このタブから送った回答か表に出ているタブだけ
        const speakNow = ttsReplyRef.current && (talkRef.current === "thinking" || talkRef.current === "off")
          && (ownRepliesRef.current.has(message.messageId) || document.visibilityState === "visible")
          && lastSpokenRef.current !== message.messageId;
        if (speakNow && message.content) tts.feed(message.messageId, message.content, false);
        continue;
      }
      if (!streamingSeenRef.current.delete(message.messageId)) continue;   // この画面で流れていた回答だけ
      if (lastSpokenRef.current === message.messageId) continue;          // 購読し直しても 2 度読まない
      // 同じ会話を別のタブ・PWA でも開いていると、そちらも同じ回答を購読する。読むのはこのタブから送った回答か、
      // 表に出ているタブだけ（裏のタブは iPhone では鳴らせず、表のタブの読み上げとぶつかる）
      if (!ownRepliesRef.current.has(message.messageId) && document.visibilityState !== "visible") continue;
      lastSpokenRef.current = message.messageId;
      // 生成中に読み始めていれば残りを読み切る（読み始めていなければ、ここから全部を読む）
      if (ttsReplyRef.current && message.content.trim()) tts.feed(message.messageId, message.content, true);
      if (talkRef.current === "thinking") void speakThenListen(message.content, message.messageId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages]);
  // 会話を切り替えたら、読み上げと会話モードを止める（最初の発言で会話が作られたときは止めない）
  const prevConvRef = useRef(convId);
  useEffect(() => {
    const previous = prevConvRef.current;
    prevConvRef.current = convId;
    if (!previous || previous === convId) return;
    if (talkRef.current !== "off") stopTalk(); else tts.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convId]);

  // ---- 送信待ちの要望（生成中に送ったもの。サーバーが持ち、回答が終わったら送る） ----
  type QueueState = { items: QueuedItem[]; generating_message_id: string | null; held: boolean };
  const { data: queue, refetch: refetchQueue } = useQuery({
    queryKey: ["chat-queue", convId],
    queryFn: () => api<QueueState>(`/chat/conversations/${convId}/queue`),
    enabled: Boolean(convId),
    refetchInterval: (q) => (busy || (q.state.data?.items.length ?? 0) > 0 ? 1500 : false),
  });
  // WebSocket の通知は送信 API の応答やキューの再取得より先に届くことがある。
  // 待ち行列の古い応答が来ても、回答に載せた ID は二重に出さない。
  const queueItems = useMemo(() => {
    if (!convId || !queue?.items.length) return [];
    const delivered = new Set<string>();
    for (const m of messages) {
      for (const seg of m.timeline ?? []) if (seg.k === "n" && seg.id) delivered.add(seg.id);
    }
    return queue.items.filter((item) => !delivered.has(item.id));
  }, [convId, messages, queue?.items]);
  const [removedQueue, setRemovedQueue] = useState<{ ids: string[]; label: string } | null>(null);
  useEffect(() => {
    if (!removedQueue) return;
    const timer = window.setTimeout(() => setRemovedQueue(null), 10_000);
    return () => window.clearTimeout(timer);
  }, [removedQueue]);
  const queueCall = async <T,>(path: string, init: Parameters<typeof api>[1], fail: string): Promise<T | null> => {
    try {
      return await api<T>(`/chat/conversations/${convId}/queue${path}`, init);
    } catch (e) {
      show(e instanceof Error ? e.message : fail, "error");
      return null;
    } finally {
      void refetchQueue();
    }
  };
  const editQueued = async (id: string, content: string) =>
    (await queueCall(`/${id}`, { method: "PATCH", json: { content } }, "書き直せませんでした")) !== null;
  const deleteQueued = async (id: string) => {
    if (await queueCall(`/${id}`, { method: "DELETE" }, "取り消せませんでした")) {
      setRemovedQueue({ ids: [id], label: "送信待ちを 1 件取り消しました" });
    }
  };
  const sendingSteers = useRef(new Set<string>());
  const steerQueued = async (id: string) => {
    if (sendingSteers.current.has(id)) return;
    sendingSteers.current.add(id);
    try {
      if (await queueCall(`/${id}/steer`, { method: "POST" }, "今は伝えられませんでした")) {
        qc.setQueryData<QueueState>(["chat-queue", convId], (old) => old && {
          ...old, items: old.items.filter((item) => item.id !== id),
        });
        show("作業中の OpenCode に伝えました");
      }
    } finally {
      sendingSteers.current.delete(id);
    }
  };
  const clearQueued = async () => {
    const result = await queueCall<{ ids: string[] }>("", { method: "DELETE" }, "取り消せませんでした");
    if (result?.ids.length) setRemovedQueue({ ids: result.ids, label: `送信待ちを ${result.ids.length} 件取り消しました` });
  };
  const restoreQueued = async () => {
    const ids = removedQueue?.ids ?? [];
    setRemovedQueue(null);
    for (const id of ids) await queueCall(`/${id}/restore`, { method: "POST" }, "戻せませんでした");
  };
  const sendQueuedNow = async () => { await queueCall("/dispatch", { method: "POST" }, "送れませんでした"); };
  // hold で貯めた要望: 画面の処理（自動判定・ワークフロー）が終わったら送る。止めた・失敗した後は送らない
  const deferredQueueRef = useRef(false);
  useEffect(() => {
    if (busy || !deferredQueueRef.current || !convId) return;
    deferredQueueRef.current = false;
    const last = [...messages].reverse().find((m) => m.role === "assistant");
    if (last && ["canceled", "failed", "interrupted"].includes(last.persistStatus ?? "")) return;
    // サーバーの生成で終わったなら、サーバーがもう送っている（409 は気にしない）
    void api(`/chat/conversations/${convId}/queue/dispatch`, { method: "POST" }).catch(() => undefined).finally(() => void refetchQueue());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy, convId]);
  // サーバーが送信待ちを送り始めたら（この画面の外で始まった生成も）、会話を読み直して購読する
  const syncingRef = useRef(false);
  useEffect(() => {
    const generating = queue?.generating_message_id;
    if (!convId || busy || !generating || syncingRef.current) return;
    if (messages.some((m) => m.messageId === generating && !m.streaming)) return;   // 終わったのを知っている
    syncingRef.current = true;
    const cid = convId;
    void (async () => {
      try {
        const data = await api<{ conversation: ConversationSummary; messages: PersistMsg[] }>(`/chat/conversations/${cid}/messages`);
        if (convIdRef.current !== cid) return;
        if (data.conversation.confidential) rememberConversationLock(cid, true);
        setMessages(data.messages.map((m) => restoreMessage(machine, cid, m)));
        const live = data.messages.find((m) => m.role === "assistant" && m.status === "generating");
        if (live) {
          setBusy(true);
          try { await streamMessage(live.id); } finally { setBusy(false); }
        }
      } catch {
        // 次の確認で拾い直す
      } finally {
        syncingRef.current = false;
        void refetchQueue();
        qc.invalidateQueries({ queryKey: ["chat-conversations"] });
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queue?.generating_message_id, busy, convId]);

  /** 実行完了までポーリングし、signal.display の値を集めて返す。 */
  const pollExecution = async (execId: number): Promise<string> => {
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      const ex = await hereApi<{ status: string; error: string; outputs: Record<string, { value?: unknown }> }>(
        `/workflow-runner/executions/${execId}`,
      );
      if (["QUEUED", "RUNNING", "WAITING"].includes(ex.status)) continue;
      const displays = Object.values(ex.outputs || {}).map((entry) => entry.value).filter((value) => value !== undefined && value !== null).map((value) => typeof value === "string" ? value : JSON.stringify(value, null, 2));
      if (ex.status === "SUCCEEDED")
        return displays.length ? displays.join("\n\n") : "✅ 実行が完了しました（表示ノードなし）";
      return `❌ 実行が ${ex.status} で終了しました${ex.error ? `: ${ex.error}` : ""}${displays.length ? `\n\n${displays.join("\n\n")}` : ""}`;
    }
    return "⏱ 実行が長時間続いています。実行履歴で状態を確認してください。";
  };

  /** 自動ビルド（生成→検証→登録→実行→修正）を WS で実行しログを流す。 */
  const autoBuild = (gen: GenData, useExisting: boolean) => {
    if (protectedView || lockBusy) {
      show("秘密の会話ではワークフローを作成・実行できません", "error");
      return;
    }
    if (busy) return;
    setBusy(true);
    append({
      role: "assistant",
      content: "",
      kind: "build",
      build: { lines: ["🚀 自動ビルドを開始します"], status: "RUNNING", done: false },
      streaming: true,
    });
    const ws = new WebSocket(wsUrl("/chat/build"));
    wsRef.current = ws;
    const push = (line: string, extra?: Partial<BuildState>) =>
      patchLast((m) => ({
        ...m,
        build: m.build && { ...m.build, ...extra, lines: [...m.build.lines, line] },
      }));
    ws.onopen = () =>
      ws.send(
        JSON.stringify({
          goal: gen.goal,
          name: gen.name,
          base_url: activeBase,
          model: activeModel,
          definition: useExisting ? gen.definition : undefined,
          run_check: true,
        }),
      );
    ws.onmessage = (ev) => {
      const d = JSON.parse(ev.data);
      if (d.type === "phase") {
        const label: Record<string, string> = {
          generate: `🧠 設計中（${d.attempt} 回目）`,
          validate: "🔍 定義を検証中",
          register: `📝 ワークフロー #${d.workflow_id} として登録しました`,
          run: "▶ 動作確認のため実行中...",
          check: d.status === "SUCCEEDED" ? "✅ 動作確認 OK" : `⚠️ 実行結果: ${d.status}`,
        };
        push(label[d.phase] ?? d.phase, d.workflow_id ? { workflowId: d.workflow_id } : undefined);
      } else if (d.type === "log") {
        push(d.message);
      } else if (d.type === "done") {
        const ok = d.status === "SUCCEEDED" || d.status === "REGISTERED";
        push(
          ok
            ? `🎉 完了: 「${d.name}」を登録${d.status === "SUCCEEDED" ? "し、動作確認に成功" : ""}しました`
            : "⚠️ 自動修正の上限に達しました。登録済みの定義をエディタで確認・修正してください",
          { status: d.status, workflowId: d.workflow_id ?? undefined, done: true, quality: d.quality ?? undefined },
        );
      } else if (d.type === "error") {
        push(`⚠️ ${d.message}`, { status: "FAILED", done: true });
      }
    };
    ws.onclose = () => {
      patchLast((m) => ({ ...m, streaming: false, build: m.build && { ...m.build, done: true } }));
      setBusy(false);
    };
    ws.onerror = () => ws.close();
  };

  const registerOnly = async (gen: GenData) => {
    try {
      const res = await hereApi<{ id: number; name: string }>("/chat/register-workflow", {
        method: "POST",
        json: { name: gen.name, definition: gen.definition },
      });
      show(`「${res.name}」を登録しました`);
      navigate(`/workflows/${res.id}`);
    } catch (e) {
      show(e instanceof Error ? e.message : "登録に失敗しました", "error");
    }
  };

  const currentMode = MODES.find((m) => m.id === effectiveMode)!;
  // 管理下のモデルは接続先を意識させない（どのポートで動くかは AONEXIS が決める）。
  // 外部エンドポイントだけ、区別が付くようURLを添える。
  const modelOptions =
    endpoints?.flatMap((ep) => ep.models.map((m) => {
      const external = ep.external_models?.find((item) => item.id === m);
      return {
        base: ep.base_url, model: m, managed: !!ep.managed, external: !!external,
        // auto は特定モデルを固定しない仮想モデル。転送先は AONEXIS が決める。
        label: external ? `外部｜${external.name}`
          : m === "auto" ? `自動（Models で選んだランタイム${ep.auto_resolves_to ? `・今は ${ep.auto_resolves_to.name}` : ""}）`
          : ep.managed ? (ep.model_labels?.[m] ? `${ep.model_labels[m]}（${m}）` : m) : `${m} — ${ep.base_url}`,
      };
    })) ?? [];
  const localOptions = modelOptions.filter((o) => !o.external);
  const externalOptions = modelOptions.filter((o) => o.external);
  const externalSelected = !protectedView && externalOptions.find((o) => o.base === baseUrl && o.model === model);
  const hasContent = Boolean(input.trim()) || attachments.some((a) => a.status === "ready");
  const showComposerStatus = talk !== "off" || asr.phase === "installing" || asr.active || busy || genStats !== null;

  // 検索系（Web・論文・Deep Research・Research）は「調査」1 つにまとめ、深さは入力欄の下で選ぶ
  const modeOptions = MODES
    .filter((item) => (!item.needsEdit || canFlow) && (item.id !== "run" || here) && (item.id !== "code" || canCode)
      && !SEARCH_MODES.includes(item.id) && (!protectedView || (item.id !== "gen" && item.id !== "run")))
    .map((item): { id: string; icon: string; label: string; hint: string; tile?: string } =>
      ({ id: item.id, icon: item.icon, label: item.label, hint: item.short, tile: item.tile }));
  modeOptions.splice(1, 0, { id: "investigate", icon: "🔎", label: "調査", hint: "Web・論文を調べて根拠つきで回答（深さは自動か指定）" });
  const showDepth = modeChoice === "investigate";
  // 結果の形は、報告を作るときだけ見せる（しっかり・とことんを選んだ・自動で報告を作ると判定した）
  const makesReport = effectiveMode === "deep" || effectiveMode === "research";
  const showShape = !secret && makesReport;
  const reportLevel: ResearchLevelId = showDepth && researchDepth === "thorough" ? "thorough" : "standard";
  const papersOn = showDepth && papers && !secret;
  // OpenCode の会話（道具を使った回答がある）か、いま OpenCode で送るなら、権限の札を出す
  const showPermissionPill = opencodeAvailable && (effectiveMode === "code" || inCodeConversation);
  const currentPermission = PERMISSION_MODES.find((m) => m.id === permissionMode) ?? PERMISSION_MODES[0];
  // プランは OpenCode を使う場面でだけ効く（チャット・調査では関係ない）
  const planActive = !protectedView && opencodeAvailable && codeAgent === "plan";
  const latestAssistant = [...messages].reverse().find((m) => m.role === "assistant");
  const latestStep = latestAssistant?.streaming ? latestAssistant.progress?.[latestAssistant.progress.length - 1] : undefined;
  const drafting = latestStep?.phase === "team_draft" ? latestStep.label : "";
  const latestCodeTurnId = [...messages].reverse().find((m) => m.role === "assistant" && m.answeredBy === "code" && m.messageId)?.messageId;
  const canSteer = busy && Boolean(latestAssistant?.streaming && latestAssistant.messageId && latestAssistant.answeredBy === "code");
  // 前回の OpenCode の回答より後に、チャット・調査の発言があるか（引き継ぐものがあるか）
  // ＋メニューの「開発対象」: 作業場を作るときは選べる・作業場を選んでいるときは表示だけ
  const wsIsBody = wsSource === "controldeck";
  const wsCanManage = can("settings.manage");
  const wsEffectiveTarget = wsTarget && !(wsTarget === "controldeck" && !(wsIsBody && wsCanManage)) ? wsTarget
    : wsIsBody && wsCanManage ? "controldeck" : "llm_app";
  const chosenWorkspace = selectedWorkspace(codeProject, workspaces);
  // 作業場を選んだ OpenCode は会話のモデルではなく作業場のモデルの並びで動くので、札もそれを出す
  // OpenCode のときの札: 会話のモデルと別のモデル（既定・OpenCode 専用）ならその名前。同じなら会話の札のまま。
  // 何も決まっていない（選んでおらず既定も無い）ときだけ、作業場の順番の札
  const codePill = codeEffective && codeEffective !== model ? findChoice(choices, codeEffective)?.name : undefined;
  const chosenModel = effectiveMode === "code" ? (chosenWorkspace ? "" : codeEffective || model) : model;
  const headerPill = choiceName(choices, own, chosenModel) ?? (!protectedView && effectiveMode === "code"
    ? (codePill || (codeEffective ? modelPill : workspaceModelPill(chosenWorkspace)) || modelPill)
    : modelPill);
  const devTarget: DevTargetState | null = effectiveMode !== "code" ? null
    : codeProject === WS_NEW ? {
      mode: "create", target: wsEffectiveTarget,
      capabilities: wsCaps ?? [...(targetInfo(wsEffectiveTarget)?.capabilities ?? [])],
      isBody: wsIsBody, canManage: wsCanManage,
      onTarget: (id) => { setWsTarget(id); setWsCaps(null); },
      onCapability: (id: CapabilityId, on) => {
        const base = wsCaps ?? [...(targetInfo(wsEffectiveTarget)?.capabilities ?? [])];
        setWsCaps(on ? [...new Set([...base, id])] : base.filter((c) => c !== id));
      },
    } : chosenWorkspace ? {
      mode: "view", target: chosenWorkspace.target ?? "", capabilities: chosenWorkspace.capabilities ?? [],
      isBody: chosenWorkspace.source === "controldeck", canManage: wsCanManage, onTarget: () => {}, onCapability: () => {},
    } : null;
  const plusActions: PlusAction[] = [
    {
      id: "talk", icon: <IconConversation />, label: "会話モード", short: "会話モード", hint: "声で話して、声で聞く",
      disabled: busy || asr.active || asr.phase === "installing", onSelect: startTalk,
    },
  ];
  if (opencodeAvailable && pendingHandoff && effectiveMode !== "code") {
    plusActions.push({
      id: "handoff", icon: <IconTerminal />, label: "OpenCode に引き継ぐ", short: "引き継ぐ",
      hint: "この会話をもとに作業",
      onSelect: () => {
        chooseMode("code");
        if (!input.trim()) setInput("ここまでの会話の内容をもとに実装してください。");
        window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 50);
      },
    });
  }
  if (opencodeAvailable && inCodeConversation && effectiveMode === "code" && modeChoice !== "investigate") {
    plusActions.push({
      id: "investigate-for-code", icon: <IconSearch />, label: "調べて OpenCode に渡す", short: "調べて渡す",
      hint: "調べた結果を次の作業へ",
      onSelect: () => {
        returnChoiceRef.current = storedChoice;
        setModeChoice("investigate");
        show("調査の結果は、次に OpenCode で送るときに引き継がれます");
        window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 50);
      },
    });
  }
  if (machineFile.label) plusActions.push({ id: "machine-file", icon: <IconFolder />, label: machineFile.label, hint: "この機械へ写してから添付します", disabled: busy, onSelect: machineFile.open });
  // ＋の Nexarch（AI チームに任せる）のトグル（CT1・2026-11-29 利用者「＋の中に Nexarch のボタンをトグルのアイコンボタン
  // として、AI チームの入口に」）。入れると OpenCode のモードにし、この会話の依頼は AI チームへの依頼書の下書きになる。
  const plusToggles: PlusToggle[] = canTeam ? [{
    id: "nexarch", icon: <IconCommander />, label: "Nexarch", on: teamMode, disabled: busy,
    hint: teamMode ? draftsByChat ? "AI チームに任せる（入）: 押すと、ふつうの会話に戻す" : "AI チームに任せる（入）: 押すと、この会話で OpenCode が作る形に戻す" : "AI チームに任せる: 会話で決めたことを依頼書にして、チームに頼む",
    onToggle: () => {
      const next = !teamMode;
      setTeamModeFor(next);
      if (next) {
        if (draftsByChat) {
          if (!["auto", "chat"].includes(modeChoice)) chooseMode("auto");
        } else if (effectiveMode !== "code") chooseMode("code");
        show(inCodeConversation || messages.some((m) => m.projectPath)
          ? "Nexarch: 頼みたいことを書いて送ると、AI チームへの依頼書の下書きを作ります"
          : "Nexarch: 作業場所（プロジェクト）を選び、頼みたいことを書いて送ってください");
        window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 50);
      } else {
        show(draftsByChat ? "ふつうの会話に戻しました" : "この会話で OpenCode が作る形に戻しました");
      }
    },
  }] : [];
  const historyProps = {
    conversations: allConversations,
    currentId: convId,
    currentOn: machine.id,
    away: awayMachines.length > 0 && <AwayChats machines={awayMachines} onLeave={() => setHistoryOpen(false)} />,
    busy,
    onOpen: pickListed,
    onNew: newConversation,
    onNewHere: here ? undefined : () => { localStorage.removeItem(LS_CONV); setHistoryOpen(false); navigate("/assistant"); },
    onRename: renameConversation,
    onDelete: setDeletingConversation,
    onArchive: (conversation: ConversationSummary, archived: boolean) => void archiveConversation(conversation, archived),
    onSwipeDelete: swipeDeleteConversation,
    archivedConversations,
    onShowArchived: setShowArchived,
    workspaceStates,
  };
  /** 失敗・中断した回答の「再試行」: 直前の自分の発言をもう一度送る。 */
  /** 失敗した最後の回答をやり直す: 直前の自分の発言を、付けていた画像ごと送り直す。
   * 入力欄の下書き・添付を巻き込まないよう、それがあるときは再試行を出さない。 */
  const retryFrom = (index: number) => {
    for (let i = index - 1; i >= 0; i -= 1) {
      const original = messages[i];
      if (original.role !== "user") continue;
      const imageIds = (original.images ?? [])
        .map((url) => decodeURIComponent(url.split("/").pop() ?? ""))
        .filter((id) => /^[0-9a-f]{16}\.(png|jpg|webp|gif)$/.test(id));
      if (imageIds.length && convIdRef.current) {
        // 画像を添付に戻してから送る（描き直しの後で送る。send は描画時点の添付を読む）
        const cid = convIdRef.current;
        setAttachments(imageIds.map((id) => ({ id, name: id, kind: "image" as const, status: "ready" as const, preview: attachmentUrl(machine, cid, id) })));
        pendingResend.current = original.content;
      } else {
        void send(original.content);
      }
      return;
    }
  };
  const canRetry = !busy && !input.trim() && attachments.length === 0;

  // 返事の中のコマンドを Terminal で実行する（2026-11-27 依頼・管理者だけ。
  // 場所はその会話の作業場か、選んでいなければホーム）
  const runWorkspace = selectedWorkspace(codeProject, workspaces);
  /** ほかの機械で、新しいコードの会話を始める（会話もファイルもその機械に置く）。書いた文と新しい名前は持っていく。 */
  const copy = useMachineCopy(machine.id, true);
  /** Project Lab に出るプロジェクト（作業場などは出ない）なら、開く道。 */
  const labLinkOf = (path?: string) => {
    const name = can("project_lab.view") && path ? codeProjects?.projects.find((p) => p.path === path || `${codeProjects.root.replace(/\/+$/, "")}/${p.name}` === path)?.name : undefined;
    return name && machine.link(`/project-lab?project=${encodeURIComponent(name)}`);
  };
  const goPlace = (on: string, project = "") => {
    if (attachments.length || attachingRef.current > 0) {
      show("添付は、ほかの機械へ持っていけません。外してから選んでください", "error");
      return false;
    }
    navigate(machineOf(on).link(`/assistant?project=${encodeURIComponent(project)}`), { state: { draft: input, newName: project ? "" : codeNewName } });
    return true;
  };
  const chooseProject = (value: string) => {
    if (value === COPY_PROJECT) return copy.open({ name: codeProject, path: codeProjects?.projects.find((p) => p.name === codeProject)?.path ?? "" });
    setSleeping("");
    if (!value.startsWith(AWAY_PREFIX)) return setCodeProject(value);
    const [on, ...name] = value.slice(AWAY_PREFIX.length).split(":");
    goPlace(on, name.join(":"));
  };
  const choosePlace = (place: MakePlace) => {
    if (place.id === machine.id || place.state === "asleep") setSleeping(place.id === machine.id ? "" : place.id);
    else if (!goPlace(place.id)) return;
    rememberPlace(place.id);
  };
  // 作る場所の初めの値は、前に選んだ場所。この機械で作れないときは、作れる機械。OpenCode を選んだときに 1 回だけ決める
  const placeSettled = useRef(askProject !== null);
  const newHere = codeProject === "__new__" && messages.length === 0 && !convId;
  useEffect(() => {
    if (placeSettled.current || storedChoice !== "code" || !here || !newHere || !appMeta || places.length < 2) return;
    const last = places.find((item) => item.id === lastPlace() && item.state !== "off");
    const first = last ?? places.find((item) => item.state === "ready") ?? places.find((item) => item.state === "checking") ?? places.find((item) => item.state === "asleep");
    if (first?.state === "checking") return;
    placeSettled.current = true;
    if (!first?.id) return;
    if (first.state === "asleep") setSleeping(first.id);
    else if (!attachments.length) goPlace(first.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedChoice, here, newHere, appMeta, places]);
  const sleepingPlace = sleeping ? places.find((item) => item.id === sleeping) : undefined;
  useEffect(() => {
    if (!sleeping || !newHere || sleepingPlace?.state !== "ready") return;
    setSleeping("");
    goPlace(sleeping);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sleepingPlace?.state]);
  // コードの作業では、作る場所と使う AI を入力欄のすぐ上で選ぶ（使える機械が手元だけなら、どちらも出さない）
  const showPlace = effectiveMode === "code" && newHere && places.length > 1;
  const aiSelect = effectiveMode === "code" && places.length > 1 && !chosenWorkspace && codeProject !== WS_NEW && !codeOnlyAway && choices && (
    choices.groups.some((group) => group.models.length) ? <label data-code-ai className={makePlaceBox}>
      <span className="shrink-0 text-[11px] text-zinc-500 dark:text-zinc-400">AI</span>
      <ModelSelect choices={choices} own={own ?? choices.machine ?? "この機械"} value={codeEffective || model} onPick={pickModel} mode="code" label="使う AI"
        className="min-h-11 min-w-0 flex-1 truncate bg-transparent pr-1 dark:bg-zinc-900" />
    </label> : <p role="status" className="flex min-h-11 min-w-0 flex-1 items-center text-xs text-zinc-500">使える AI がありません</p>);
  const runPlaceValue = runWorkspace?.repo_path ?? null;
  const runPlaceLabel = runWorkspace ? `作業場 ${runWorkspace.name}` : "ホーム";
  // 「ターミナルで開く」: 画面内で走らせたセッションの続きを手で行う（同じセッションの Terminal へ移る）
  const openRunInTerminal = (sessionId: string) => {
    setRunRequest(null);
    navigate(machine.link(`/terminal?session=${encodeURIComponent(sessionId)}`));
  };

  return (
    <StopContext.Provider value={runningJob ? () => void stopRunning() : null}>
    <RunCommandContext.Provider value={can("settings.manage") ? (request) => setRunRequest(request) : null}>
    <DiffAskContext.Provider value={busy || hasContent ? null : (text) => { setCodeAgent("build"); rememberPrefs({ agent: "build" }); void send(text, "build", "code"); }}>
    <ConversationLockContext.Provider value={{ locked: secret, publicDiagnostics: !!convId && knownPrivacyId === convId && !secret && !privacyLoadFailed, open: () => setLockSheet(true), hiddenOn: hiddenNoticeOn }}>
    <section
      data-assistant-shell
      aria-label={assistantName}
      className="flex h-full min-h-0 w-full min-w-0 max-w-full overflow-hidden overscroll-none bg-zinc-50 dark:bg-zinc-950"
    >
      {/* PC: 会話の履歴の列（畳める。状態は端末に覚える） */}
      {!historyCollapsed && (
        <aside data-assistant-history-sidebar className="hidden w-72 shrink-0 border-r border-zinc-200/80 bg-zinc-100/60 dark:border-zinc-800/80 dark:bg-zinc-900/60 lg:block">
          <ConversationHistory
            {...historyProps}
            header={<HistoryHeader action={
              <button type="button" onClick={() => setHistoryCollapsedSaved(true)} aria-label="履歴を閉じる" aria-expanded title="履歴を閉じる"
                className="-mr-1.5 grid h-11 w-11 shrink-0 place-items-center rounded-xl text-xl text-zinc-600 transition-colors hover:bg-zinc-200/60 dark:text-zinc-300 dark:hover:bg-zinc-800">
                <IconHistoryPanel />
              </button>
            } />}
          />
        </aside>
      )}
      {/* 携帯: 上の行の履歴ボタンで左から出るシート */}
      <HistorySheet open={historyOpen} onClose={() => setHistoryOpen(false)}>
        <ConversationHistory {...historyProps} header={<HistoryHeader action={<HistoryCloseButton onClose={() => setHistoryOpen(false)} />} />} />
      </HistorySheet>
      {lockSheet && (
        <LockSheet
          isNew={!convId}
          canVault={!!convId && messages.length > 0}
          vaultBlocked={busy ? "回答が終わってから作れます（途中の回答は写せません）。" : !vaultFrom ? "まだ保存された発言がありません。" : ""}
          busy={lockBusy}
          onVault={() => void openVault()}
          onLock={() => { setLockSheet(false); void makeSecret(); }}
          onClose={() => setLockSheet(false)}
        />
      )}
      {runRequest && (
        <RunCommandSheet request={runRequest} placeLabel={runPlaceLabel} placeValue={runPlaceValue}
          onClose={() => setRunRequest(null)} onOpenTerminal={openRunInTerminal}
          onAttach={(text) => setInput((current) => current.trim() ? `${current.replace(/\s+$/, "")}\n\n${text}` : text)} />
      )}
      {deletingConversation && (
        <ConfirmDialog
          title={japaneseRetentionCopy ? "会話を削除" : "Delete conversation"}
          message={japaneseRetentionCopy
            ? `「${deletingConversation.title}」の発言と会話に保存した添付原本を削除します。この操作は元に戻せません。Knowledge の検索用資料や開発プロジェクトにコピーしたファイルは別管理で、この操作では削除されません。`
            : `Delete the messages and original attachments stored with “${deletingConversation.title}”. This action cannot be undone. Knowledge search materials and files copied into development projects are managed separately and are not deleted by this action.`}
          confirmLabel={japaneseRetentionCopy ? "削除する" : "Delete"}
          cancelLabel={japaneseRetentionCopy ? "キャンセル" : "Cancel"}
          onConfirm={() => void confirmDeleteConversation()}
          onClose={() => { setDeletingConversation(null); setDeleteMemories(false); }}
        >
          <label className="mt-3 flex min-h-11 items-center gap-2 text-sm">
            <input type="checkbox" checked={deleteMemories} onChange={(e) => setDeleteMemories(e.target.checked)} className="h-5 w-5 shrink-0" />
            {japaneseRetentionCopy ? "この会話から作った記憶も消す" : "Also delete memories created from this conversation"}
          </label>
        </ConfirmDialog>
      )}

      <div data-assistant-main className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* 上の行。殻の上の行と同じ高さ・同じ面: ☰・履歴・題名（押して名前を変更）・モデル。 */}
        <div data-assistant-topbar className={SHELL_TOPBAR_CLASS}>
        <div className="flex h-14 min-w-0 items-center gap-1 px-3 md:px-5">
          <ShellMenuButton className="-ml-1.5" />
          <button
            type="button"
            onClick={toggleHistory}
            aria-label="会話の履歴"
            aria-haspopup="dialog"
            title="会話の履歴"
            data-assistant-history-button
            className={`grid h-11 w-11 shrink-0 place-items-center rounded-xl text-xl text-zinc-600 transition-colors hover:bg-zinc-200/60 active:bg-zinc-200 dark:text-zinc-300 dark:hover:bg-zinc-800 dark:active:bg-zinc-700 md:-ml-1.5 ${historyCollapsed ? "" : "lg:hidden"}`}
          >
            <IconHistoryPanel />
          </button>
          <h1 className="min-w-0 flex-1 text-[15px] font-semibold leading-6 tracking-tight">
            {renamingTitle && convId ? (
              <TitleEditor
                initial={conversationTitle}
                label="会話名"
                onDone={(title) => {
                  setRenamingTitle(false);
                  if (title && title !== conversationTitle) void renameConversation({ id: convId, title: conversationTitle, updated_at: "" }, title);
                }}
                className="h-10 w-full min-w-0 rounded-lg border border-accent-500 bg-white px-2 text-[15px] font-medium outline-none ring-2 ring-accent-500/20 dark:bg-zinc-900"
              />
            ) : convId ? (
              <button
                type="button"
                onClick={() => setRenamingTitle(true)}
                title="押して名前を変更"
                aria-label={`会話名: ${conversationTitle}（押して名前を変更）`}
                data-assistant-title
                className="block min-h-11 max-w-full truncate rounded-lg px-2 text-left transition-colors hover:bg-zinc-200/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:hover:bg-zinc-800"
              >
                {conversationTitle}
              </button>
            ) : (
              <span data-assistant-title className="block truncate px-2">{NEW_CHAT_TITLE}</span>
            )}
          </h1>
          <MachineTag className="max-w-[6rem]" />
          <button
            onClick={() => setShowSettings((v) => !v)}
            aria-label={showSettings ? "AI設定を閉じる" : "AI設定を開く"}
            aria-expanded={showSettings}
            title={headerPill ? `${headerPill}（押してモデルを選ぶ）` : "設定"}
            data-model-pill
            className={`flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-xl px-2.5 text-xs font-medium transition-colors ${
              showSettings ? "bg-accent-50 text-accent-700 dark:bg-accent-600/15 dark:text-accent-400" : "text-zinc-600 hover:bg-zinc-200/60 dark:text-zinc-300 dark:hover:bg-zinc-800"
            }`}
          >
            <IconChip className="shrink-0 text-lg" />
            <span className="max-w-[5.5rem] truncate max-[359px]:hidden sm:max-w-[13rem]">{headerPill || "設定"}</span>
          </button>
          {here && <button
            type="button"
            disabled={privacyPending || lockBusy}
            data-secret-lock={confidential || (!convId && newSecret) ? "locked" : "open"}
            onClick={() => (confidential ? show("この会話は秘密です。外部への調査と外部の AI を使いません。解除できません") : !convId && newSecret ? show("秘密の会話として始めます。送ると、外部への調査と外部の AI を使いません") : setLockSheet(true))}
            aria-label={confidential || (!convId && newSecret) ? "秘密の会話（通信のロック中。解除できません）" : "この会話を秘密にする（通信のロック）"}
            title={confidential || (!convId && newSecret) ? "秘密の会話（通信のロック中。解除できません）" : "この会話を秘密にする（通信のロック）"}
            className={`grid h-11 w-11 shrink-0 place-items-center rounded-xl text-xl transition-colors ${
              confidential || (!convId && newSecret)
                ? "bg-amber-100 text-amber-700 hover:bg-amber-200/70 dark:bg-amber-500/15 dark:text-amber-300 dark:hover:bg-amber-500/25"
                : "text-zinc-600 hover:bg-zinc-200/60 dark:text-zinc-300 dark:hover:bg-zinc-800"
            }`}
          >
            {confidential || (!convId && newSecret) ? <IconLock /> : <IconLockOpen />}
          </button>}
          {here && <WaitingTeams currentConversation={convId} busy={busy} onOpen={(id) => void openConversation(id)} />}
          {shell?.extras}
        </div>
        </div>

        {/* 設定パネル */}
        {showSettings && (
          <div className="grid max-h-[50dvh] min-w-0 shrink-0 auto-rows-max gap-2.5 overflow-y-auto overflow-x-hidden overscroll-contain border-b border-zinc-200 bg-zinc-50/60 px-4 py-3 text-sm dark:border-zinc-800 dark:bg-zinc-900/60 sm:grid-cols-2">
            <label className="block">
              <span className="mb-1 block text-xs text-zinc-500">LLM モデル</span>
              {protectedView ? (
                secretGroups.some((group) => group.models.length) && choices
                  ? <ModelPicker own={null} choices={{ ...choices, groups: secretGroups }} value={activeModel} onPick={pickModel} mode="chat" />
                  : <p role="status" className="text-sm">{activeModel === "auto" ? "Auto" : activeModel}（ローカル限定）</p>
              ) : choices && choices.groups.length ? (
                <ModelPicker choices={choices} own={own} value={effectiveMode === "code" ? codeEffective || model : model}
                  onPick={pickModel} mode={effectiveMode === "code" ? "code" : "chat"} />
              ) : !here ? (
                <p role="status" className="py-1.5 text-sm">{choices ? `${machineName} から使える AI がありません` : "AI の一覧を読んでいます…"}</p>
              ) : modelOptions.length ? (
                <select
                  value={`${baseUrl}|${model}`}
                  onChange={(e) => {
                    const [b, m] = e.target.value.split("|");
                    setBaseUrl(b);
                    setModel(m);
                  }}
                  className="w-full min-w-0 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm"
                >
                  {!modelOptions.some((o) => o.base === baseUrl && o.model === model) && (
                    <option value={`${baseUrl}|${model}`}>{model || "モデルを選択"}</option>
                  )}
                  {localOptions.map((o) => (
                    <option key={`${o.base}|${o.model}`} value={`${o.base}|${o.model}`}>
                      {o.label}
                    </option>
                  ))}
                  {/* 外部のモデルはローカルと混ぜず、送信されることが分かる見出しの下に並べる。 */}
                  {externalOptions.length > 0 && (
                    <optgroup label="外部（フロンティア）— 外部へ送信">
                      {externalOptions.map((o) => (
                        <option key={`${o.base}|${o.model}`} value={`${o.base}|${o.model}`}>
                          {o.label}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
              ) : (
                <div className="flex min-w-0 gap-1.5">
                  <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://127.0.0.1:8765/api/v1/llm/v1" className="min-w-0 w-1/2 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
                  <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="llama3.2" className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
                </div>
              )}
              {protectedView && (
                <span role="note" data-secret-model-reason className="mt-1 block min-w-0 break-words rounded-lg bg-zinc-100 px-2 py-1.5 text-[11px] leading-relaxed text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200">
                  {choices?.secret_reason || "守る資料を含む会話なので、外部のモデルは使えません。この PC か手元の機械（home_lan）のモデルを選んでください"}
                </span>
              )}
              {externalSelected && (
                <span role="note" className="mt-1 block rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
                  外部へ送信: 会話・添付・検索や道具の結果が {externalSelected.label.replace(/^外部｜/, "").split(" / ")[0]} へ送られます。秘密の情報を扱う会話ではローカルのモデルを選んでください。
                </span>
              )}
            </label>
            {showPermissionPill && <RoleModels />}
            <div>
              <label htmlFor="assistant-voice-style" className="mb-1 block text-xs text-zinc-500">会話モードの回答傾向</label>
              <select id="assistant-voice-style" value={talkStyle} onChange={(e) => chooseTalkStyle(e.target.value)} aria-label="会話モードの回答傾向"
                className="w-full min-w-0 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm">
                {VOICE_STYLES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
              </select>
              <p className="mt-1 text-[11px] text-zinc-500">
                性別は <Link to="/models?tab=speech" className="underline">Models の TTS / ASR</Link> の設定を使います。
              </p>
            </div>
            {here && <>
            <div data-secret-conversation className="min-w-0 rounded-lg border border-zinc-200 bg-white px-2.5 py-2 text-xs leading-relaxed dark:border-zinc-700 dark:bg-zinc-900 sm:col-span-2">
              {confidential ? (
                <p className="text-zinc-600 dark:text-zinc-300">
                  <span className="font-medium text-zinc-800 dark:text-zinc-100">🔒 秘密の会話</span>
                  　この会話では外部への調査と外部の AI を使いません（解除できません）。
                </p>
              ) : convId ? (
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <button type="button" onClick={() => setLockSheet(true)}
                    className="min-h-11 rounded-lg border border-zinc-300 px-3 text-sm font-medium hover:bg-zinc-100 dark:border-zinc-600 dark:hover:bg-zinc-800">
                    この会話を秘密にする
                  </button>
                  <span className="min-w-0 flex-1 text-zinc-500 dark:text-zinc-400">鍵のかけ方（この会話／金庫）を選べます。かけると外部への調査と外部の AI を使いません。</span>
                </div>
              ) : (
                <label className="flex min-h-11 min-w-0 items-center gap-2">
                  {/* 一度入れたら外せない（鍵の確認で「解除できません」と伝えているため。2026-11-21） */}
                  <input type="checkbox" checked={newSecret} disabled={newSecret} onChange={(e) => { if (e.target.checked) setLockSheet(true); }} className="h-5 w-5 shrink-0" />
                  <span className="min-w-0">
                    <span className="block text-sm font-medium text-zinc-800 dark:text-zinc-100">秘密の会話として始める</span>
                    <span className="block text-zinc-500 dark:text-zinc-400">{newSecret ? "ロックしました。外部への調査と外部の AI を使いません（解除できません）。" : "外部への調査と外部の AI を使いません（解除できません）。"}</span>
                  </span>
                </label>
              )}
            </div>
            <div data-memory-conversation className="min-w-0 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs leading-relaxed dark:border-zinc-700 dark:bg-zinc-900 sm:col-span-2">
              <p className="pt-1 text-zinc-500 dark:text-zinc-400">記憶（設定の「AI アシスタント」の「AI の記憶」で全体の設定を変えられます）</p>
              <label className="flex min-h-11 min-w-0 items-center gap-2">
                <input type="checkbox" checked={memFlags.no_use} onChange={(e) => void setMemFlag("no_use", e.target.checked)} className="h-5 w-5 shrink-0" />
                <span className="min-w-0 text-sm font-medium text-zinc-800 dark:text-zinc-100">この会話で記憶を使わない</span>
              </label>
              <label className="flex min-h-11 min-w-0 items-center gap-2">
                <input type="checkbox" checked={memFlags.no_save} onChange={(e) => void setMemFlag("no_save", e.target.checked)} className="h-5 w-5 shrink-0" />
                <span className="min-w-0 text-sm font-medium text-zinc-800 dark:text-zinc-100">この会話を記憶に残さない</span>
              </label>
            </div>
            <div data-auto-resume-setting className="min-w-0 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs leading-relaxed dark:border-zinc-700 dark:bg-zinc-900 sm:col-span-2">
              <label className="flex min-h-11 min-w-0 items-center gap-2">
                <input type="checkbox" checked={autoResumeOn} onChange={(e) => void changeAutoResume(e.target.checked)} className="h-5 w-5 shrink-0" />
                <span className="min-w-0">
                  <span className="block text-sm font-medium text-zinc-800 dark:text-zinc-100">更新・再起動の後に自動で再開する</span>
                  <span className="block text-zinc-500 dark:text-zinc-400">止まった作業を続きから再開します。書き換えの途中だったときは確認します（全会話の設定）。</span>
                </span>
              </label>
            </div>
            </>}
            {(showDepth || makesReport) && (
              <div data-research-sources className="space-y-2 sm:col-span-2">
                <fieldset>
                  <legend className="mb-1 text-xs text-zinc-500">調査の情報源</legend>
                  {!makesReport && <p className="mb-1.5 text-[11px] leading-relaxed text-zinc-500">「さっと」は Web だけを使います（「論文だけ」なら論文）。下の選択は「しっかり」「とことん」で使います。</p>}
                  <div className="flex flex-wrap gap-1.5">
                    {showDepth && !secret && (
                      <label className={SOURCE_LABEL}>
                        <input type="checkbox" checked={papers} onChange={(event) => chooseResearch(researchDepth, event.target.checked)} />
                        論文だけ
                      </label>
                    )}
                    {RESEARCH_SOURCES.map(([value, label]) => (
                      <label key={value} className={`${SOURCE_LABEL} ${papersOn ? "opacity-50" : ""}`}>
                        <input
                          type="checkbox"
                          disabled={papersOn}
                          checked={papersOn ? value === "academic" : deepSources.includes(value)}
                          onChange={(event) => setDeepSources((current) => event.target.checked
                            ? [...current, value]
                            : current.filter((item) => item !== value))}
                        />
                        {label}
                      </label>
                    ))}
                  </div>
                  <label className="mt-2 flex items-center gap-2 text-xs">
                    <input type="checkbox" checked={deepHistoryFor === (convId || "")}
                      onChange={(event) => setDeepHistoryFor(event.target.checked ? (convId || "") : null)} />
                    今回だけ、この会話の過去資料も探す
                  </label>
                  {!papersOn && !deepSources.length && deepHistoryFor !== (convId || "") && (
                    <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">調査の情報源を選び直してください。</p>
                  )}
                  <p className="mt-1 text-[11px] leading-relaxed text-zinc-500">今回選んだ添付は、報告の証拠に未対応です（過去資料への切り替えも行いません）。ローカルコードは許可したフォルダを読み取り専用で調べます。</p>
                </fieldset>
                <label className="block">
                  <span className="mb-1 block text-xs text-zinc-500">ローカルコードproject（任意）</span>
                  <input value={deepProjectPath} onChange={(event) => setDeepProjectPath(event.target.value)} placeholder="files.allowed_roots 配下の絶対path" className="w-full rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
                </label>
              </div>
            )}
          </div>
        )}

        {/* 開いている間に、相手の機械が寝た・つながらなくなった */}
        {!machineReady && (
          <div role="status" data-assistant-away className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-amber-200 bg-amber-50 px-4 py-1.5 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
            <span className="min-w-0 flex-1">{machineName}: {stateLabel(machineView) || "使えません"}</span>
            {machineView?.state === "asleep" && machineView.can_wake && <WakeButton id={machine.id} className="min-h-11 shrink-0 rounded-xl border border-amber-300 px-3 text-sm font-medium disabled:opacity-60 dark:border-amber-800" />}
          </div>
        )}
        {confidential && convId && (() => {
          const back = vaultSource(convId, conversationTitle, conversations);
          return <LockedStrip vault={conversationTitle.startsWith(VAULT_TITLE) || !!back} onBack={back && !busy ? () => void pickConversation(back) : undefined} />;
        })()}
        {/* メッセージ */}
        <div
          ref={scrollRef}
          onScroll={(event) => {
            const element = event.currentTarget;
            stickToBottomRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 96;
          }}
          data-assistant-messages
          className="min-h-0 min-w-0 flex-1 touch-pan-y space-y-4 overflow-x-hidden overflow-y-auto overscroll-contain px-3 py-5 [-webkit-overflow-scrolling:touch] sm:px-5"
        >
          {/* いまの回答のリストだけ。動いている間か、終わっていない項目があるときに出す */}
          <TodoFloat todos={latestAssistant?.todos} tools={latestAssistant?.tools} agent={latestAssistant?.agent}
            active={busy || Boolean(latestAssistant?.todos?.some((t) => t.status !== "completed" && t.status !== "cancelled"))} />
          {messages.length === 0 && (
            <div data-assistant-empty className="ad-empty mx-auto max-w-md pt-[12vh] text-center">
              {/* PC（1360px〜）: あいさつ・試せること・続きから。押しても送らない（入力欄に書き出しを入れるだけ） */}
              {deskWide && <AssistantWelcome name={assistantName} secret={secret} canCode={opencodeAvailable && !protectedView} recent={allConversations ?? []}
                onOpen={pickListed}
                onStarter={(text) => { setInput(text); window.setTimeout(() => { const el = composerRef.current; el?.focus({ preventScroll: true }); el?.setSelectionRange?.(text.length, text.length); }, 30); }} />}
              <div className="ad-old-empty">
              <p aria-hidden className="mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-accent-50 text-2xl text-accent-600 dark:bg-accent-600/15 dark:text-accent-300">{modeChoice === "auto" ? "✦" : currentMode.icon}</p>
              <p className="mt-4 text-xl font-semibold tracking-tight">{assistantName}</p>
              <p className="mt-1.5 text-xs leading-relaxed text-zinc-500 dark:text-zinc-400">
                {modeChoice === "auto" ? "何でも聞いてください。内容に合わせて、対話・検索・調査・ワークフローを自動で選びます。" : `${currentMode.label} — ${currentMode.hint}`}
              </p>
              {effectiveMode === "gen" && (
                <p className="mt-3 rounded-xl bg-zinc-100 p-3 text-left text-xs leading-relaxed text-zinc-500 dark:bg-zinc-800/60 dark:text-zinc-400">
                  例:「毎朝 8 時に arXiv で LLM の論文を検索して要約を Discord に送る」
                  「URL を入力すると本文を要約してナレッジに登録するフロー」
                </p>
              )}
              </div>
            </div>
          )}
          <div className="mx-auto max-w-3xl space-y-5">
            {messages.map((m, i) => (
              <Fragment key={m.messageId ?? i}>
              <MessageBubble
                msg={m}
                conversationId={convId}
                canRevertChanges={!busy && !!m.messageId && m.messageId === latestCodeTurnId}
                labLink={labLinkOf(m.projectPath)}
                onChangesReverted={(id) => {
                  setMessages((prev) => prev.map((x) => (x.messageId === id ? { ...x, reverted: true } : x)));
                  show("この回の変更を取り消しました");
                }}
                onRetry={canRetry && i === messages.length - 1 ? () => retryFrom(i) : undefined}
                onRegister={registerOnly}
                onAutoBuild={autoBuild}
                onOpen={(id) => (here ? navigate(`/workflows/${id}`) : show(`このワークフローは ${machineName} にあります`))}
                onReference={(referenceId) => {
                  setInput((current) => `${current}${current && !current.endsWith(" ") ? " " : ""}[${referenceId}] `);
                }}
                onAnswerPermission={answerPermission}
                onBuildFromPlan={!busy && !hasContent && i === messages.length - 1 && m.agent === "plan" && m.persistStatus === "completed"
                  ? () => { setCodeAgent("build"); rememberPrefs({ agent: "build" }); void send("このプランで実装してください。", "build", "code"); } : undefined}
                onProceedRecommended={!busy && !hasContent && i === messages.length - 1 && m.agent && m.answeredBy === "code" && m.persistStatus === "completed"
                  ? (text, build) => {
                    if (build) { setCodeAgent("build"); rememberPrefs({ agent: "build" }); }
                    void send(text, build ? "build" : m.agent, "code");
                  } : undefined}
                onResearchRerun={!busy && !hasContent && m.role === "assistant" ? (opts) => {
                  const query = opts.query || [...messages.slice(0, i)].reverse().find((x) => x.role === "user")?.content || "";
                  if (query) void send(query, undefined, undefined, opts);
                } : undefined}
                onPlanReply={!busy && !hasContent && i === messages.length - 1 && m.deepPlan?.status === "awaiting"
                  ? (go, shape) => void send(go ? "続けて" : "やめて", undefined, undefined, { shape }) : undefined}
                editing={!!m.messageId && editingId === m.messageId}
                actionsDisabled={busy}
                onAction={(action) => void onMessageAction(m, action)}
                onResend={async (text, signal) => { if (m.messageId) await resendEdited(m.messageId, text, signal); }}
                resendDisabled={busy}
                onCancelEdit={() => setEditingId(null)}
              />
              {m.role === "assistant" && m.answeredBy === "code" && (
                <UsbHint project={usbProject} text={`${m.content ?? ""}\n${(m.tools ?? []).map((t) => t.output ?? "").join("\n")}`} />
              )}
              </Fragment>
            ))}
            {restoring && (
              <RestoreDialog busy={restoreBusy} onConfirm={(choice) => void confirmRestore(choice)} onClose={() => setRestoring(null)} />
            )}
            {deleting && (
              <ConfirmDialog
                title="メッセージを削除"
                message={deleting.role === "user" ? "この発言と、その回答を削除します。元に戻せません。" : "この回答を削除します。元に戻せません。"}
                confirmLabel="削除する"
                onConfirm={() => void confirmDelete()}
                onClose={() => setDeleting(null)}
              />
            )}
          </div>
        </div>

        {/* 入力欄 */}
        <div
          data-assistant-composer
          className="assistant-composer-safe min-w-0 max-w-full shrink-0 bg-transparent px-3 pt-2 sm:px-5"
        >
          <div className="mx-auto max-w-3xl">
          {effectiveMode === "run" && (
            <select
              value={runTarget}
              onChange={(e) => setRunTarget(e.target.value ? Number(e.target.value) : "")}
              className="mb-2 w-full rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-900"
            >
              <option value="">実行するワークフローを選択...</option>
              {workflows?.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          )}
          {(effectiveMode === "code" || draftsTeam(modeChoice)) && (<>
            <div className="mb-2 flex min-w-0 gap-1.5">
              <select
                aria-label={effectiveMode === "code" ? "作業フォルダ（OpenCode のプロジェクト）" : "チームの作業場所（プロジェクト）"}
                value={codeProject}
                onChange={(e) => chooseProject(e.target.value)}
                className={`min-h-11 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-900 ${codeProject === "__new__" && !codeOnlyAway ? "w-32 shrink-0" : "min-w-0 flex-1"}`}
              >
                {/* 入口は「➕ 新規作成」のすぐ下（2026-11-22 利用者の決定。選択欄の外に別のボタンは作らない）。
                    CodeDEV は残るプロジェクト、作業場は一時の写しで寿命が違うので optgroup で分ける */}
                <option value="__new__">➕ 新規作成</option>
                {!codeOnlyAway && <>
                {effectiveMode === "code" && <option value={WS_NEW}>🧪 ＋ 新しい作業場（AONEXIS を直す・試す）</option>}
                {/* 今のプロジェクトの場所を後から替える（元は残す） */}
                {effectiveMode === "code" && usbProject && copy.label && <option value={COPY_PROJECT}>📤 {usbProject} を{copy.label}</option>}
                <optgroup label={here ? "CodeDEV のプロジェクト" : `${machineName} のプロジェクト`}>
                  {(codeProjects?.projects ?? []).map((p) => (
                    <option key={p.name} value={p.name}>📚 {p.name}</option>
                  ))}
                  {codeFolderPath && <option value="__folder__">📁 {codeFolderPath}</option>}
                </optgroup>
                {effectiveMode === "code" && <optgroup label="作業場（一時）">
                  {(workspaces ?? []).map((w) => (
                    <option key={w.name} value={workspaceValue(w.name)}>🧪 {w.name}（{w.source_label}{w.target ? `・${targetInfo(w.target)?.badge ?? ""}` : ""}）</option>
                  ))}
                </optgroup>}
                </>}
                {/* ほかの機械のプロジェクト。選ぶと、その機械で新しい会話を始める */}
                {effectiveMode === "code" && elsewhere.filter((place) => place.projects.length).map((place) => (
                  <optgroup key={place.on} label={`${place.name} のプロジェクト`}>
                    {place.projects.map((p) => <option key={p.name} value={`${AWAY_PREFIX}${place.on}:${p.name}`}>📚 {p.name}（{place.name}）</option>)}
                  </optgroup>
                ))}
              </select>
              {!codeOnlyAway && codeProject === "__new__" && (
                <input
                  value={codeNewName}
                  onChange={(e) => setCodeNewName(e.target.value)}
                  aria-label="新しいプロジェクトの名前"
                  placeholder={draftsTeam(modeChoice) ? "プロジェクト名（例: my-app）" : "名前（空なら自動）"}
                  className="min-w-0 flex-1 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 font-mono text-sm dark:border-zinc-700 dark:bg-zinc-900"
                />
              )}
              {!showPlace && aiSelect}
              {!codeOnlyAway && <button
                type="button"
                onClick={() => setCodePicker(true)}
                aria-label="フォルダから選択"
                title="フォルダから選択（CodeDEV外はコピーして取り込みます）"
                className="grid w-10 shrink-0 place-items-center rounded-lg border border-zinc-300 text-base dark:border-zinc-700"
              >📁</button>}
            </div>
            {showPlace && <div data-make-place className="mb-2 flex min-w-0 gap-1.5">
              <MakePlaceSelect places={places} value={sleepingPlace?.id ?? machine.id} onPick={choosePlace} />
              {sleepingPlace ? <WakeButton key={sleepingPlace.id} id={sleepingPlace.id} label="起こして作る"
                className="min-h-11 shrink-0 rounded-lg bg-accent-600 px-3 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-60" /> : aiSelect}
            </div>}
            {effectiveMode === "code" && usbProject && copy.label && <MachineCopies only={usbProject} />}
          </>)}
          {effectiveMode === "code" && (codeProject.startsWith(WS_PREFIX) || codeProject === WS_NEW) && (
            <WorkspaceBar
              value={codeProject}
              workspaces={workspaces ?? []}
              busy={busy}
              projects={codeProjects?.projects ?? []}
              source={wsSource}
              onSource={(next) => { setWsSource(next); if (next !== "controldeck") { setWsTarget((t) => (t === "controldeck" ? "" : t)); setWsCaps((c) => (c ? c.filter((x) => x !== "mirror") : c)); } }}
              target={wsEffectiveTarget}
              capabilities={wsCaps}
              onCreated={(name) => { setCodeProject(workspaceValue(name)); setWsTarget(""); setWsCaps(null); }}
              onDeleted={() => setCodeProject("__new__")}
            />
          )}
          {codePicker && (
            <FilePicker
              mode="dir"
              title="プロジェクトフォルダを選択（CodeDEV外はコピーして取り込み）"
              initialPath={codeFolderPath || undefined}
              onSelect={(p) => { setCodeFolderPath(p); setCodeProject("__folder__"); setCodePicker(false); }}
              onClose={() => setCodePicker(false)}
            />
          )}
          {here && convId && <ConversationTeams conversationId={convId} drafting={drafting} talks={!draftsByChat}
            onAsk={(text) => { if (!busy) void send(text); else { setInput(text); composerRef.current?.focus({ preventScroll: true }); } }}
            onDraftInput={(text) => { setInput(text); window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 30); }} />}
          {convId && <QueuedRequests items={queueItems} held={Boolean(queue?.held)} removed={removedQueue}
            onEdit={editQueued} onDelete={(id) => void deleteQueued(id)} onRestore={() => void restoreQueued()}
            onSendNow={() => void sendQueuedNow()} onClear={() => void clearQueued()}
            canSteer={canSteer} onSteer={(id) => void steerQueued(id)} />}
          {effectiveMode === "code" && attachments.some((a) => a.kind === "document" && a.status === "ready") && (
            <p className="mb-1 px-1 text-xs text-zinc-500 dark:text-zinc-400">
              {japaneseRetentionCopy
                ? "開発に送る資料は作業フォルダにもコピーします。コピーされたファイルは会話を削除しても残ります。"
                : "Documents sent for development are copied to the work folder. Copies are not deleted when this conversation is deleted."}
            </p>
          )}
          {attachments.length > 0 && (
            <div aria-label="今回の添付" className="mb-1.5 flex max-h-[30dvh] flex-wrap gap-1.5 overflow-y-auto">
              {attachments.map((a) => (
                <span key={a.id} className="relative flex items-center gap-1.5 overflow-hidden rounded-full border border-zinc-200 bg-white py-1 pl-2.5 pr-1 text-[11px] text-zinc-600 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300">
                  {a.preview
                    ? <img src={a.preview} alt="" className="h-6 w-6 shrink-0 rounded object-cover" />
                    : <span aria-hidden>{a.kind === "image" ? "🖼️" : a.kind === "archive" ? "📦" : "📄"}</span>}
                  <span className="min-w-0 max-w-[16rem] [overflow-wrap:anywhere]">{a.name}</span>
                  {a.status === "uploading" ? (
                    <span className="flex shrink-0 items-center gap-1 pr-1.5 tabular-nums text-zinc-500"
                      role="progressbar" aria-label={`${a.name}を送信中`} aria-valuemin={0} aria-valuemax={100}
                      aria-valuenow={Math.round((a.progress ?? 0) * 100)}>
                      {(a.progress ?? 0) >= 1
                        ? <span className="animate-pulse">{a.kind === "document" ? "資料に登録中…" : a.kind === "archive" ? "中身を確認中…" : "保存中…"}</span>
                        : <>{Math.round((a.progress ?? 0) * 100)}%</>}
                      {/* チップの下端の進捗バー。送り終わったら処理中の流れる帯にする */}
                      <span aria-hidden className="absolute inset-x-0 bottom-0 h-0.5 bg-zinc-100 dark:bg-zinc-800">
                        <span className={`block h-full bg-accent-500 transition-[width] duration-200 ${(a.progress ?? 0) >= 1 ? "animate-pulse" : ""}`}
                          style={{ width: `${Math.max(4, Math.round((a.progress ?? 0) * 100))}%` }} />
                      </span>
                    </span>
                  ) : a.kind === "document" ? (
                    <>
                      <span className="text-[10px] text-emerald-600 dark:text-emerald-400">今回添付</span>
                      <button type="button" onClick={() => setAttachments((prev) => prev.filter((x) => x.id !== a.id))}
                        aria-label={`${a.name}を今回の添付から外す`} title="保存済みの資料は削除しません"
                        className="grid h-5 w-5 place-items-center rounded-full text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 dark:hover:bg-zinc-800">×</button>
                    </>
                  ) : a.kind === "archive" ? (
                    <>
                      <span className="text-[10px] text-zinc-500">{a.files ?? 0} ファイル・送ると展開</span>
                      <button type="button" onClick={() => {
                        setAttachments((prev) => prev.filter((x) => x.id !== a.id));
                        // サーバーに置いた圧縮ファイル（最大 200 MiB）も消す
                        if (convIdRef.current) void api(`/chat/conversations/${convIdRef.current}/attachments/${a.id}`, { method: "DELETE" }).catch(() => {});
                      }}
                        aria-label={`${a.name}を取り消す`} className="grid h-5 w-5 place-items-center rounded-full text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 dark:hover:bg-zinc-800">×</button>
                    </>
                  ) : (
                    <button type="button" onClick={() => {
                      if (a.preview) URL.revokeObjectURL(a.preview);
                      setAttachments((prev) => prev.filter((x) => x.id !== a.id));
                    }}
                      aria-label={`${a.name}を取り消す`} className="grid h-5 w-5 place-items-center rounded-full text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 dark:hover:bg-zinc-800">×</button>
                  )}
                </span>
              ))}
            </div>
          )}
          <input ref={fileInputRef} type="file" multiple className="hidden"
            accept="image/png,image/jpeg,image/webp,image/gif,.pdf,.txt,.csv,.tsv,.md,.log,.json,.jsonl,.yaml,.yml,.xml,.html,.css,.py,.js,.ts,.sh,.sql,.toml,.ini,.zip,.7z,.rar,.tar,.tgz,.tar.gz,.tbz2,.tar.bz2,.txz,.tar.xz"
            onChange={(e) => { const picked = Array.from(e.target.files ?? []); e.target.value = ""; void attachFiles(picked); }} />
          {/* 入力カード（上が本文、下が道具の行: 添付・機能・音声・送信）。状態は
              カードの下に固定高で置き、表示が変わっても入力位置を動かさない。 */}
          {privacyPending && <p role="status" className="px-2 text-xs text-zinc-500">{privacyLoadFailed
            ? "会話の設定を確認できないため送信できません。再読み込みするか、履歴から会話を開き直してください。"
            : "会話の設定を確認中…"}</p>}
          <div data-assistant-input-card data-agent={planActive ? "plan" : "build"} className={`w-full min-w-0 rounded-3xl border bg-white shadow-sm transition dark:bg-zinc-900 ${planActive
            ? "border-sky-400 ring-2 ring-sky-400/20 dark:border-sky-600"
            : "border-zinc-200 focus-within:border-accent-500/70 focus-within:ring-2 focus-within:ring-accent-500/15 dark:border-zinc-700"}`}>
            <textarea
              ref={composerRef}
              data-assistant-input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onCompositionStart={() => { composerComposing.current = true; }}
              onCompositionEnd={(e) => {
                composerComposing.current = false;
                setInput(e.currentTarget.value);
                resizeComposer(e.currentTarget);
              }}
              onBlur={() => { composerComposing.current = false; }}
              onPaste={(e) => {
                // クリップボードの画像（スクリーンショット・コピーした画像）を添付にする。文字の貼り付けはそのまま。
                const images = Array.from(e.clipboardData.files).filter((f) => f.type.startsWith("image/"));
                // Excel・Word などは文字と一緒に画像版も入れる。文字があれば文字の貼り付けとして扱う。
                if (images.length === 0 || e.clipboardData.getData("text/plain").trim()) return;
                e.preventDefault();
                void attachFiles(images);
              }}
              onKeyDown={(e) => {
                // WebKit は変換の確定で isComposing=false を先に返すことがある。
                if (composerComposing.current || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void send();
                } else if (e.key === "Tab" && e.shiftKey && showPermissionPill) {
                  // Claude Code と同じく Shift+Tab で権限モードを切り替える
                  e.preventDefault();
                  cyclePermissionMode();
                }
              }}
              rows={1}
              placeholder={
                draftsTeam(modeChoice) ? "AI チームに頼みたいことを入力..."
                : planActive ? "プラン: 何を計画しますか"
                : effectiveMode === "gen"
                  ? "作りたいワークフローを日本語で説明..."
                  : effectiveMode === "run"
                    ? "ワークフローへの入力（{{trigger.message}}）..."
                    : "メッセージを入力..."
              }
              className="block max-h-40 w-full min-w-0 resize-none border-0 bg-transparent px-4 pb-1 pt-3.5 text-base leading-6 outline-none placeholder:text-zinc-400 sm:text-[15px]"
            />
            <div data-assistant-input-row className="flex w-full min-w-0 items-center gap-1 p-1.5">
              {talk !== "off" ? (
                <>
                  {/* 会話モード: 聞く → 考える → 話す を停止まで繰り返す */}
                  <span data-talk-phase={talk} className={`grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg ${talk === "listening" ? "bg-emerald-50 dark:bg-emerald-950/40" : "bg-zinc-100 dark:bg-zinc-800"}`} aria-hidden>
                    {talk === "speaking" ? <IconSpeaker /> : talk === "thinking" ? <span className="animate-pulse">…</span> : <IconMic />}
                  </span>
                  {talk === "listening"
                    ? <VoiceWave meter={asr.meter} finishing={false} />
                    : <span className="min-w-0 flex-1 truncate px-1 text-sm text-zinc-600 dark:text-zinc-300">
                      {talk === "starting" ? "マイクを準備しています…" : talk === "thinking" ? "回答を待っています…" : "回答を読み上げています"}
                    </span>}
                  {talk === "speaking" && (
                    <button type="button" onClick={() => tts.stop()} aria-label="読み上げを飛ばして話す" title="読み上げを飛ばして話す"
                      className="min-h-11 shrink-0 rounded-full px-3 text-xs font-medium text-zinc-600 hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:text-zinc-300 dark:hover:bg-zinc-800">飛ばす</button>
                  )}
                  <SpeakerToggle on={ttsReply} speaking={tts.speaking} onToggle={toggleTtsReply} />
                  <button type="button" onClick={stopTalk} aria-label="会話モードを止める" title="会話モードを止める"
                    className="flex h-11 shrink-0 items-center gap-1.5 rounded-full bg-zinc-900 px-4 text-sm font-medium text-white shadow-sm transition hover:bg-zinc-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white">
                    <IconStop className="text-base" />停止
                  </button>
                </>
              ) : asr.active ? (
                <>
                  {/* 聞いている間（Claude のように波形と時間を出す）。✕ は取り消し（この回の文字を戻す）、✓ は終わり */}
                  <button type="button" onClick={cancelVoice} aria-label="音声入力を取り消す" title="取り消す（この回に入れた文字を戻す）"
                    className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg text-zinc-600 hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:text-zinc-300 dark:hover:bg-zinc-800">✕</button>
                  <VoiceWave meter={asr.meter} finishing={asr.phase === "finishing"} />
                  <button type="button" onClick={() => void asr.finish()} disabled={asr.phase !== "listening"}
                    aria-label="音声入力を終える" title="終える（文字は入力欄に残ります）"
                    className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-accent-600 text-lg font-bold text-white shadow-sm transition hover:bg-accent-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 disabled:opacity-60">✓</button>
                </>
              ) : (
                <>
              <PlusMenu
                attachDisabled={busy}
                onAttach={() => fileInputRef.current?.click()}
                mode={modeChoice}
                modeOptions={modeOptions}
                detectedLabel={currentMode.label}
                routing={routing}
                onModeChange={(id) => chooseMode(id as AssistantModeChoice)}
                permission={opencodeAvailable ? { mode: permissionMode, editable: canChangePermissionMode, onChange: (m) => void changePermissionMode(m) } : null}
                agent={opencodeAvailable ? { mode: codeAgent, onChange: changeCodeAgent } : null}
                actions={plusActions}
                toggles={plusToggles}
                devTarget={devTarget}
                usb={projectUsb.control}
              />
              {projectUsb.sheet}
              {copy.sheet}
              {machineFile.sheet}
              <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden">
                {modeChoice === "auto" ? (
                  <span data-mode-detected aria-live="polite" className="min-w-0 truncate px-1 text-xs text-zinc-500 dark:text-zinc-400">
                    <IconSparkle aria-hidden className="mr-1 inline align-[-2px]" />自動 · {routing ? "計画中…" : currentMode.label}
                  </span>
                ) : (
                  <ComposerPill icon={modeIcon(modeChoice, modeOptions.find((o) => o.id === modeChoice)?.icon ?? "✦")}
                    label={modeOptions.find((o) => o.id === modeChoice)?.label ?? currentMode.label}
                    title={`機能: ${modeOptions.find((o) => o.id === modeChoice)?.label ?? currentMode.label}（タップで自動に戻す）`} kind="mode"
                    onClick={() => { if (returnChoiceRef.current) finishOneShot(); else chooseMode("auto"); }} />
                )}
                {(confidential || (!convId && newSecret)) && (
                  // ほかのアイコン（マイク・スピーカー）と同じフラットなボタン。ロック中だと分かるよう線の色だけ琥珀色
                  // （2026-11-21 利用者「周りがオレンジの鍵を、他のアイコンと同じフラットに」）
                  <button type="button" data-composer-pill="secret" onClick={() => setShowSettings(true)}
                    title="秘密の会話: 外部への調査と外部の AI を使いません（タップで設定を開く）"
                    aria-label="秘密の会話: 外部への調査と外部の AI を使いません（タップで設定を開く）"
                    className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg text-amber-600 transition hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:text-amber-400 dark:hover:bg-zinc-800">
                    <IconLock />
                    <span data-pill-label className="sr-only">秘密の会話</span>
                  </button>
                )}
                {teamMode && (
                  <ComposerPill icon={<IconCommander className="text-base" />} label="Nexarch" kind="nexarch"
                    title="Nexarch: AI チームに任せる（タップで切る）" onClick={() => setTeamModeFor(false)} />
                )}
                {planActive ? (
                  <ComposerPill icon={agentIcon("plan", "text-base")} label="プラン" tone="plan"
                    title="プラン（タップでビルドに戻す・PC は Shift+Tab）"
                    kind="plan" onClick={cyclePermissionMode} />
                ) : showPermissionPill && (
                  <ComposerPill icon={permissionIcon(permissionMode, "text-base")}
                    label={currentPermission.label} tone={permissionMode === "auto" ? "accent" : "amber"}
                    title={canChangePermissionMode ? `OpenCode の権限: ${currentPermission.label}（押すと切替・PC は Shift+Tab）` : `OpenCode: ビルド（押すとプランへ）`}
                    kind="permission" onClick={cyclePermissionMode} />
                )}
              </div>
              <SpeakerToggle on={ttsReply} speaking={tts.speaking} onToggle={toggleTtsReply} />
              <button
                type="button"
                onClick={startVoice}
                disabled={asr.phase === "installing"}
                aria-label="音声で入力"
                title={asr.phase === "installing" ? "音声入力モデルを導入中" : "音声で入力（止めるまで聞き続けます）"}
                className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-lg text-zinc-600 transition hover:bg-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 disabled:opacity-50 dark:text-zinc-300 dark:hover:bg-zinc-800"
              >
                <IconMic />
              </button>
              {busy && runningJob && (
                <button type="button" onClick={() => void stopRunning()} aria-label="止める" title="止める"
                  className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-zinc-900 text-white shadow-sm transition hover:bg-zinc-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white">
                  <IconStop className="text-base" />
                </button>
              )}
              {/* 生成中も、書いてあれば送れる（送信待ちに入り、回答が終わったら送る） */}
              {(!busy || !runningJob || hasContent) && (
                <button
                  onClick={() => void send()}
                  disabled={!hasContent || privacyPending || lockBusy}
                  aria-label={busy ? "送信待ちに入れる" : "送信"}
                  title={busy ? "送信待ちに入れる（回答が終わったら送ります）" : "送信（Enter）"}
                  className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-accent-600 text-white shadow-sm transition hover:bg-accent-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent-500/40 disabled:bg-zinc-200 disabled:text-zinc-400 disabled:shadow-none dark:disabled:bg-zinc-800 dark:disabled:text-zinc-600"
                >
                  {busy && !hasContent ? <span className="animate-pulse">…</span> : <IconSend className="text-base" />}
                </button>
              )}
                </>
              )}
            </div>
          </div>
          {/* 状態の行。指で使う端末（キーボードの案内が要らない）では、出すものが無いとき行ごと畳む
              （iPhone で入力欄の下が空きすぎていた。2026-11-17） */}
          <div data-assistant-composer-status aria-live="polite"
            className={`min-w-0 items-center gap-1.5 px-3 text-[10px] leading-none text-zinc-500 ${
              showComposerStatus || showDepth || showShape ? "flex h-8" : "hidden h-8 [@media(pointer:fine)]:flex"}`}>
            {showDepth && (
              <ChoicePicker kind="depth" label="深さ" title="調べる深さ" value={researchDepth}
                choices={depthChoices(researchLevelOf(displayedDecision.mode), researchShape)} onChange={(depth) => chooseResearch(depth, papers)}
                more={{ name: "情報源を選ぶ", note: `いまは ${papersOn ? "論文だけ" : makesReport ? RESEARCH_SOURCES.filter(([id]) => deepSources.includes(id)).map(([, label]) => label).join("・") || "なし" : "Web だけ"}`,
                  onSelect: () => {
                    setShowSettings(true);
                    window.setTimeout(() => document.querySelector("[data-research-sources]")?.scrollIntoView({ block: "center" }), 50);
                  } }} />
            )}
            {showShape && <ChoicePicker kind="shape" label="形" title="結果の形" value={researchShape} choices={shapeChoices(reportLevel)} onChange={setResearchShape} />}
            {papersOn && (
              <button type="button" data-research-papers onClick={() => chooseResearch(researchDepth, false)} aria-label="論文だけで調べます（押すと外します）"
                className="flex h-7 shrink-0 items-center gap-0.5 whitespace-nowrap rounded-lg bg-accent-50 px-1 text-[11px] font-medium text-accent-700 outline-none focus-visible:ring-2 focus-visible:ring-accent-500/50 dark:bg-accent-950/40 dark:text-accent-300">
                論文だけ<span aria-hidden>✕</span>
              </button>
            )}
            {showComposerStatus ? (talk !== "off" ? (
              <span className="min-w-0 truncate">{asr.phase === "installing" ? "初回の音声入力モデルを導入中…" : asr.phase === "permission" ? "マイクの許可を待っています…"
                : talk === "listening" ? "会話モード: 話し終えて少し黙ると送ります · 停止で終わる" : talk === "thinking" ? "会話モード: 回答を待っています" : "会話モード: 読み上げ中（飛ばすとすぐ話せます）"}</span>
            ) : asr.phase === "installing" || asr.active ? (
              <span className="min-w-0 truncate">{asr.phase === "installing" ? "初回の音声入力モデルを導入中…" : asr.phase === "permission" ? "マイクの許可を待っています…"
                : asr.listening ? "話した区切りごとに入力欄へ入れます · ✓ で終わる（最長 60 分）" : "残りを文字にしています…"}</span>
            ) : (
              <>
                <GenStatsBadge stats={genStats} busy={busy} />
                {busy && genStats?.waking && (
                  // 別の機械が起きるのを待っている間だけ。押すと、この機械のモデルがすぐ答える（起こすのは続き、次の発言は起きた機械が答える）
                  <button type="button" data-answer-here onClick={() => { void api("/chat/answer-here", { method: "POST", json: { node: genStats.waking, message: genStats.turn ?? "" } }).catch(() => show("切り替えられませんでした", "error")); }}
                    className="flex h-7 shrink-0 items-center whitespace-nowrap rounded-lg bg-accent-50 px-2 text-[11px] font-semibold text-accent-700 outline-none hover:bg-accent-100 focus-visible:ring-2 focus-visible:ring-accent-500/50 dark:bg-accent-950/40 dark:text-accent-300 [@media(pointer:coarse)]:h-9">
                    この機械で今すぐ答える
                  </button>
                )}
              </>
            )) : (
              <span className="min-w-0 truncate [@media(pointer:coarse)]:hidden">Enterで送信 · Shift+Enterで改行</span>
            )}
          </div>
          {/* 行を畳んだときは、ホームバーの帯の分だけ空ける（帯が無い・WebView が短いときは最小限） */}
          {!(showComposerStatus || showDepth || showShape) && (
            <div aria-hidden className="assistant-composer-gap hidden [@media(pointer:coarse)]:block" />
          )}
          </div>
        </div>
      </div>
      {/* PC（1360px〜）: 文脈の列。いまある値を読むだけ（送受信には触らない） */}
      {deskWide && <AssistantSide isNew={messages.length === 0} secret={secret} away={here ? "" : machineName} brain={findChoice(choices, chosenModel)?.machine ?? ""}
        externalName={externalSelected ? externalSelected.label.replace(/^外部｜/, "").split(" / ")[0] : ""}
        modelPill={headerPill} modeLabel={modeChoice === "auto" ? `自動（いまは ${currentMode.label}）` : currentMode.label} modeHint={currentMode.short}
        messages={messages} settingsOpen={showSettings} onOpenSettings={() => setShowSettings(true)} onLock={() => setLockSheet(true)} />}
    </section>
    </ConversationLockContext.Provider>
    </DiffAskContext.Provider>
    </RunCommandContext.Provider>
    </StopContext.Provider>
  );
}
