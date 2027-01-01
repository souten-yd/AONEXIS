import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import {
  authorizeAddonBridgeCall,
  createAddonFileGrant,
  openAddonBridge,
  type AddonBridgeSession,
  type EffectiveAddon,
  type EffectiveContribution,
} from "../../api/addons";
import { passAddonGrant } from "../../api/addonBorrow";
import { ApiError } from "../../api/client";
import { HERE, machineOf } from "../../api/machine";
import { FilePicker } from "../../components/FilePicker";
import { BottomSheet } from "../../components/ui";
import type { ProjectLabSummary } from "../../api/projectLab";
import { ACCENTS, useTheme, useToasts } from "../../stores";
import { useShell } from "../../layouts/shell";
import { AddonStatusChip, addonStateMessage } from "./AddonStatus";
import { beginCapture } from "../../lib/audioSession";
import { prefersReducedMotion, useReducedMotion } from "../../lib/motion";

interface BridgeRequest {
  id: string;
  method: string;
  params?: Record<string, unknown>;
  session_nonce?: string;
  type?: string;
  shortcut?: string;
  action?: string;
}

interface ThemeTokens {
  token_version: "1.0";
  color_scheme: "light" | "dark";
  accent: string;
  bg: string;
  surface: string;
  text: string;
  border: string;
  muted: string;
  radius_sm: number;
  radius_md: number;
  spacing_unit: number;
  density: "comfortable" | "compact";
  locale: "en" | "ja";
  safe_area: { top: number; right: number; bottom: number; left: number };
  motion_reduced: boolean;
}

interface FileBridgeRequest {
  purpose: "pick" | "export";
  mode: "file" | "dir";
  title: string;
  suggestedName?: string;
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
}

interface ProjectBridgeRequest {
  title: string;
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
}

/** Add-on が古い名前で呼ぶブリッジの口の読み替え（Add-on の作り直しで正しい名前に直るまで）。 */
const BRIDGE_METHOD_ALIASES: Record<string, string> = { "host.files.export": "host.file.export" };

const NO_INSETS = { top: 0, right: 0, bottom: 0, left: 0 };

/** 端末の Safe Area を px で測る。全画面の拡張機能へ渡す（frame の中の env() は端末で値が違う）。 */
function measureInsets(): ThemeTokens["safe_area"] {
  const probe = document.createElement("div");
  probe.style.cssText = "position:fixed;visibility:hidden;padding:var(--cd-safe-area-top) env(safe-area-inset-right) var(--cd-safe-area-bottom) env(safe-area-inset-left)";
  document.body.append(probe);
  const style = getComputedStyle(probe);
  const read = (value: string) => Math.round(parseFloat(value) || 0);
  const insets = { top: read(style.paddingTop), right: read(style.paddingRight), bottom: read(style.paddingBottom), left: read(style.paddingLeft) };
  probe.remove();
  // PC 幅では左にサイドバーがあり、frame は画面の左端に触れない。
  return matchMedia("(min-width: 768px)").matches ? { ...insets, left: 0 } : insets;
}

/** 殻が余白を取っている間は 0。全画面のときだけ、拡張機能が自分で取る量を渡す。 */
function useInsets(full: boolean): ThemeTokens["safe_area"] {
  const [insets, setInsets] = useState(NO_INSETS);
  useEffect(() => {
    const measure = () => setInsets((now) => {
      const next = full ? measureInsets() : NO_INSETS;
      return JSON.stringify(next) === JSON.stringify(now) ? now : next;
    });
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [full]);
  return insets;
}

function useThemeTokens(insets: ThemeTokens["safe_area"]): ThemeTokens {
  const theme = useTheme((state) => state.theme);
  const accent = useTheme((state) => state.accent);
  const oled = useTheme((state) => state.oled);
  const [mediaRevision, setMediaRevision] = useState(0);
  const reducedNow = useReducedMotion();
  useEffect(() => {
    const dark = matchMedia("(prefers-color-scheme: dark)");
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const changed = () => setMediaRevision((value) => value + 1);
    dark.addEventListener("change", changed);
    motion.addEventListener("change", changed);
    window.addEventListener("languagechange", changed);
    return () => {
      dark.removeEventListener("change", changed);
      motion.removeEventListener("change", changed);
      window.removeEventListener("languagechange", changed);
    };
  }, []);
  return useMemo(() => {
    const dark = theme === "dark" || (theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    return {
      token_version: "1.0",
      color_scheme: dark ? "dark" : "light",
      accent: ACCENTS.find((item) => item.id === accent)?.color ?? "#3b82f6",
      bg: dark ? (oled ? "#000000" : "#09090b") : "#fafafa",
      surface: dark ? "#18181b" : "#ffffff",
      text: dark ? "#f4f4f5" : "#18181b",
      border: dark ? "#3f3f46" : "#e4e4e7",
      muted: dark ? "#a1a1aa" : "#71717a",
      radius_sm: 8,
      radius_md: 12,
      spacing_unit: 4,
      density: "comfortable",
      locale: navigator.language.toLowerCase().startsWith("ja") ? "ja" : "en",
      safe_area: insets,
      motion_reduced: prefersReducedMotion(),
    };
  }, [accent, insets, mediaRevision, oled, theme, reducedNow]);
}

function bridgeError(error: unknown) {
  if (error instanceof ApiError && error.detail && typeof error.detail === "object") {
    const detail = error.detail as { code?: unknown; message?: unknown };
    return {
      code: typeof detail.code === "string" ? detail.code : `http_${error.status}`,
      message: typeof detail.message === "string" ? detail.message : error.message,
    };
  }
  return { code: "host_error", message: error instanceof Error ? error.message : "Host Bridgeでエラーが発生しました" };
}

function entryPath(routePath: string, contributionPath?: string): string {
  return routePath === "/" ? contributionPath || "/" : routePath;
}

/* add-on frameは allow-same-origin なしの sandbox、つまり不透明originで動く。
   ブラウザはそこでの getUserMedia を SecurityError で拒む。allow="microphone" を
   足しても変わらない: 許可は origin に紐づき、不透明originは許可を持てないため。
   そこでマイクは host が開き、frame へは PCM だけを event で渡す。 */
const CAPTURE_RATE = 16_000;
const CAPTURE_FRAME_SAMPLES = 3_200; // 200ms

interface AudioCaptureState {
  recordingId: string;
  stream: MediaStream;
  context: AudioContext;
  processor: ScriptProcessorNode;
  /** iPhone の音声の扱いを戻す（lib/audioSession） */
  endCapture: () => void;
  sequence: number;
  samples: number;
  pending: Float32Array;
}

function encodePcm(samples: Int16Array): string {
  const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
  return btoa(binary);
}

export function EmbeddedAddonView({
  addon,
  contribution,
  routePath,
  away,
  back = 0,
}: {
  addon: EffectiveAddon;
  contribution: EffectiveContribution;
  routePath: string;
  /** 借りている Add-on を動かしている機械（docs/one-desk.md「借りた Add-on の画面」）。Add-on が引き替える物（仕事・プロジェクト・ファイル）は、その機械の物になる。 */
  away?: { id: string; name: string };
  /** 動かしている機械が戻るたびに増える数。不通の間に読み直されて、つながっていない枠（断りの答えが出たまま）を、戻ったときに読み直す。 */
  back?: number;
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const show = useToasts((state) => state.show);
  const shell = useShell();
  const setFullScreen = shell?.setFullScreen;
  const [ownTopBar, setOwnTopBar] = useState(false);
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const portRef = useRef<MessagePort | null>(null);
  const sessionRef = useRef<AddonBridgeSession | null>(null);
  const notificationTimes = useRef<number[]>([]);
  const notificationDedupe = useRef(new Map<string, number>());
  const jobSubscriptions = useRef(new Map<string, number>());
  const audioCapture = useRef<AudioCaptureState | null>(null);
  const [capturing, setCapturing] = useState(false);
  const initialPath = useRef(entryPath(routePath, contribution.path));
  const [connectionKey, setConnectionKey] = useState(0);
  /* 枠の中身が、つなぎに来たか。読み込みが終わるまでに来なかった中身（Add-on の画面でない物。不通の間の断りの答えなど）は、つながっていない。 */
  const askedRef = useRef(false);
  const unlinkedRef = useRef(false);
  const [connection, setConnection] = useState<"connecting" | "ready" | "timeout" | "error">("connecting");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [title, setTitle] = useState(addon.name);
  const [fileRequest, setFileRequest] = useState<FileBridgeRequest | null>(null);
  const [projectRequest, setProjectRequest] = useState<ProjectBridgeRequest | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const runs = away ? machineOf(away.id) : HERE;
  const api = runs.api;
  /* ファイルは、手元の物（選んだら相手へ送る）と、相手にある物（相手でそのまま渡す）のどちらも選べる。 */
  const [filesAway, setFilesAway] = useState(false);
  const [passing, setPassing] = useState("");
  const projects = useQuery({
    queryKey: ["project-lab", "projects", "addon-picker", runs.id],
    queryFn: () => api<ProjectLabSummary[]>("/project-lab/projects"),
    enabled: projectRequest !== null,
  });
  const job = useQuery({
    queryKey: ["addon-job", runs.id, jobId],
    queryFn: () => api<Record<string, unknown>>(`/jobs/${encodeURIComponent(jobId as string)}`),
    enabled: jobId !== null,
    refetchInterval: jobId ? 1_000 : false,
  });
  const viewIdentity = `${addon.id}:${contribution.id}`;
  const viewIdentityRef = useRef(viewIdentity);
  if (viewIdentityRef.current !== viewIdentity) {
    viewIdentityRef.current = viewIdentity;
    initialPath.current = entryPath(routePath, contribution.path);
  }
  /* 更新で機能が増えると、承認するまでその機能だけが使えない。画面ごと消える
     よりは、使えている範囲で開いたまま、承認の入口を出すほうがよい。 */
  const pending = addon.pending_capabilities ?? [];
  /* host から言うこと（承認待ち・録音中・処理中・不調）がある間は、その行が上の余白も持つ。 */
  const notice = busy || capturing || pending.length > 0 || addon.state !== "healthy";
  /* つながっている間だけ全画面。拡張機能が落ちたら殻の ☰ が戻り、出られなくならない。 */
  const full = ownTopBar && connection === "ready" && Boolean(shell);
  const insets = useInsets(full);
  const themeTokens = useThemeTokens(useMemo(() => (notice ? { ...insets, top: 0 } : insets), [insets, notice]));
  useEffect(() => {
    setFullScreen?.(full);
    return () => setFullScreen?.(false);
  }, [full, setFullScreen]);
  /* iPhone の Safari は、固定表示の土台（#root）の中の frame で、短いのに overflow を持つ箱を描かない。
     短い知らせだけの画面が真っ暗に見えたので（2026-12-26 利用者の報告）、frame を出す間は土台の置き方を変える（index.css）。 */
  useEffect(() => {
    document.documentElement.classList.add("cd-addon-frame");
    return () => document.documentElement.classList.remove("cd-addon-frame");
  }, []);
  const framePath = initialPath.current.startsWith("/") ? initialPath.current : "/";
  const frameSrc = `/addon-frame/${encodeURIComponent(addon.id)}${framePath}`;

  const sendEvent = useCallback((event: string, data: unknown) => {
    portRef.current?.postMessage({ type: "event", event, data });
  }, []);

  /* マイクは離脱しても開いたままにしない。frameの入れ替え・画面離脱でも必ず閉じる。 */
  const stopAudioCapture = useCallback(() => {
    const capture = audioCapture.current;
    audioCapture.current = null;
    setCapturing(false);
    if (!capture) return null;
    capture.processor.onaudioprocess = null;
    try { capture.processor.disconnect(); } catch { /* すでに外れている */ }
    for (const track of capture.stream.getTracks()) track.stop();
    void capture.context.close().catch(() => undefined);
    capture.endCapture();
    return capture;
  }, []);

  useEffect(() => () => { stopAudioCapture(); }, [stopAudioCapture, viewIdentity]);

  const startAudioCapture = useCallback(async () => {
    if (audioCapture.current) throw new Error("すでに録音しています");
    let stream: MediaStream;
    // iPhone: 読み上げで再生専用にしていると、マイクを開けない（lib/audioSession）
    const endCapture = beginCapture();
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch (reason) {
      endCapture();
      const name = reason instanceof Error ? reason.name : "";
      throw new Error(name === "NotAllowedError" ? "マイクの利用が許可されていません" : "マイクを開けませんでした");
    }
    const context = new AudioContext({ sampleRate: CAPTURE_RATE });
    const source = context.createMediaStreamSource(stream);
    /* AudioWorklet は module を fetch する。host の origin なら読めるが、
       対応の幅を優先して、どの環境でも同じに動く方を使う。 */
    const processor = context.createScriptProcessor(4096, 1, 1);
    const recordingId = `rec_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
    const capture: AudioCaptureState = {
      recordingId, stream, context, processor, endCapture,
      sequence: 0, samples: 0, pending: new Float32Array(0),
    };
    processor.onaudioprocess = (event) => {
      const input = event.inputBuffer.getChannelData(0);
      const merged = new Float32Array(capture.pending.length + input.length);
      merged.set(capture.pending, 0);
      merged.set(input, capture.pending.length);
      let offset = 0;
      while (merged.length - offset >= CAPTURE_FRAME_SAMPLES) {
        const frame = new Int16Array(CAPTURE_FRAME_SAMPLES);
        let peak = 0;
        for (let index = 0; index < CAPTURE_FRAME_SAMPLES; index += 1) {
          const value = Math.max(-1, Math.min(1, merged[offset + index]));
          peak = Math.max(peak, Math.abs(value));
          frame[index] = value < 0 ? value * 0x8000 : value * 0x7fff;
        }
        sendEvent("audio.frame", {
          recording_id: recordingId,
          sequence: capture.sequence,
          sample_rate: CAPTURE_RATE,
          channels: 1,
          format: "pcm_s16le",
          peak,
          pcm: encodePcm(frame),
        });
        capture.sequence += 1;
        capture.samples += CAPTURE_FRAME_SAMPLES;
        offset += CAPTURE_FRAME_SAMPLES;
      }
      capture.pending = merged.slice(offset);
    };
    source.connect(processor);
    /* ScriptProcessor は出力へ繋がっていないと呼ばれない。無音を出して回す。 */
    const sink = context.createGain();
    sink.gain.value = 0;
    processor.connect(sink);
    sink.connect(context.destination);
    audioCapture.current = capture;
    setCapturing(true);
    return { recording_id: recordingId, sample_rate: CAPTURE_RATE, channels: 1, format: "pcm_s16le" };
  }, [sendEvent]);

  useEffect(() => {
    setConnection("connecting");
    setError("");
    setTitle(addon.name);
    setBusy(false);
    setOwnTopBar(false);
  }, [addon.name, viewIdentity]);

  useEffect(() => {
    if (!busy) return;
    const beforeUnload = (event: BeforeUnloadEvent) => event.preventDefault();
    const beforeNavigation = (event: MouseEvent) => {
      const link = (event.target as Element | null)?.closest("a[href]");
      if (!link || window.confirm("拡張機能で処理中の作業があります。移動すると失われる場合があります。移動しますか？")) return;
      event.preventDefault();
      event.stopPropagation();
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", beforeNavigation, true);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      document.removeEventListener("click", beforeNavigation, true);
    };
  }, [busy]);

  const execute = useCallback(async (request: BridgeRequest, session: AddonBridgeSession) => {
    const params = request.params ?? {};
    const approval = await authorizeAddonBridgeCall(addon.id, session, request.method, params);
    if (request.method === "host.theme.get") return themeTokens;
    if (request.method === "host.context.get") return {
      addon_id: addon.id,
      view_id: contribution.id,
      route: location.pathname,
      locale: themeTokens.locale,
      visible: document.visibilityState === "visible",
    };
    if (request.method === "host.route.open") {
      navigate(String(params.route), { replace: params.replace === true });
      return { opened: true };
    }
    if (request.method === "host.route.sync") {
      const path = String(params.path);
      const target = `/x/${addon.id}/${contribution.id}${path === "/" ? "" : path}`;
      navigate(target, { replace: params.replace === true });
      return { route: target };
    }
    if (request.method === "host.title.set") {
      setTitle(String(params.title));
      return { title: String(params.title) };
    }
    if (request.method === "host.notification.show") {
      const now = Date.now();
      notificationTimes.current = notificationTimes.current.filter((value) => now - value < 60_000);
      const dedupeKey = typeof params.dedupe_key === "string" ? params.dedupe_key : "";
      if (dedupeKey && now - (notificationDedupe.current.get(dedupeKey) ?? 0) < 60_000) return { shown: false, deduplicated: true };
      if (notificationTimes.current.length >= 6) return { shown: false, rate_limited: true };
      notificationTimes.current.push(now);
      if (dedupeKey) notificationDedupe.current.set(dedupeKey, now);
      show(`${String(params.title)}: ${String(params.message)}`, params.level === "error" ? "error" : params.level === "success" ? "success" : "info");
      return { shown: true };
    }
    if (request.method === "host.permission.has") return { has_permission: approval.has_permission === true };
    if (request.method === "host.busy.set") {
      setBusy(params.busy === true);
      return { busy: params.busy === true };
    }
    if (request.method === "host.file.pick" || request.method === "host.file.export") {
      return await new Promise((resolve, reject) => setFileRequest({
        purpose: request.method === "host.file.pick" ? "pick" : "export",
        mode: request.method === "host.file.pick" && params.mode === "dir" ? "dir" : request.method === "host.file.export" ? "dir" : "file",
        title: typeof params.title === "string" ? params.title : request.method === "host.file.export" ? "書き出し先を選択" : "拡張機能へ渡す項目を選択",
        suggestedName: typeof params.suggested_name === "string" ? params.suggested_name : undefined,
        resolve,
        reject,
      }));
    }
    if (request.method === "host.project.pick") {
      return await new Promise((resolve, reject) => setProjectRequest({
        title: typeof params.title === "string" ? params.title : "プロジェクトを選択",
        resolve,
        reject,
      }));
    }
    if (request.method === "host.audio.record.start") return await startAudioCapture();
    if (request.method === "host.audio.record.stop") {
      const current = audioCapture.current;
      if (!current) return { stopped: false };
      if (params.recording_id && String(params.recording_id) !== current.recordingId) return { stopped: false };
      stopAudioCapture();
      return {
        stopped: true,
        recording_id: current.recordingId,
        frames: current.sequence,
        sample_rate: CAPTURE_RATE,
        duration_ms: Math.round((current.samples / CAPTURE_RATE) * 1000),
      };
    }
    if (request.method === "host.job.open") {
      setJobId(String(params.job_id));
      return { opened: true, job_id: String(params.job_id) };
    }
    if (request.method === "host.job.subscribe") {
      const subscribedId = String(params.job_id);
      if (!jobSubscriptions.current.has(subscribedId)) {
        const poll = async () => {
          try {
            const value = await api<Record<string, unknown>>(`/jobs/${encodeURIComponent(subscribedId)}`);
            sendEvent("job.changed", { job_id: subscribedId, job: value });
            if (["succeeded", "failed", "canceled", "interrupted"].includes(String(value.status).toLowerCase())) stop();
          } catch (reason) {
            sendEvent("job.error", { job_id: subscribedId, error: bridgeError(reason) });
            if (reason instanceof ApiError && reason.status === 404) stop();       // 無くなった仕事を、いつまでも聞かない
          }
        };
        let over = false;
        const stop = () => {
          over = true;
          const timer = jobSubscriptions.current.get(subscribedId);
          if (timer) window.clearInterval(timer);
          jobSubscriptions.current.delete(subscribedId);
        };
        await poll();
        /* ほかの機械の仕事は、聞くたびに「その機械を使っている」と数わる。見ていない裏のタブが、機械を起こし続けないようにする。 */
        if (!over) jobSubscriptions.current.set(subscribedId, window.setInterval(() => { if (!away || document.visibilityState === "visible") void poll(); }, 1_000));
      }
      return { subscribed: true, job_id: subscribedId };
    }
    throw new Error("このHost Bridge methodは画面側でまだ利用できません");
  }, [addon.id, api, contribution.id, location.pathname, navigate, sendEvent, show, themeTokens, startAudioCapture, stopAudioCapture]);
  const executeRef = useRef(execute);
  const themeTokensRef = useRef(themeTokens);
  const shellRef = useRef(shell);
  shellRef.current = shell;
  executeRef.current = execute;
  themeTokensRef.current = themeTokens;

  useEffect(() => {
    let disposed = false;
    let refreshTimer = 0;
    const timeout = window.setTimeout(() => {
      if (!disposed && !sessionRef.current) setConnection("timeout");
    }, 8_000);
    const connect = async (event: MessageEvent) => {
      const frameWindow = iframeRef.current?.contentWindow;
      const data = event.data as { type?: unknown; bridge_version?: unknown } | null;
      if (event.source !== frameWindow || event.origin !== "null" || !data || data.type !== "control-deck-addon.connect" || data.bridge_version !== "1.0") return;
      askedRef.current = true;
      unlinkedRef.current = false;
      try {
        const session = await openAddonBridge(addon.id, contribution.id);
        if (disposed || event.source !== iframeRef.current?.contentWindow) return;
        const channel = new MessageChannel();
        portRef.current?.close();
        portRef.current = channel.port1;
        sessionRef.current = session;
        setOwnTopBar(false); // frame が読み直された。要るなら、もう一度言ってくる。
        channel.port1.onmessage = (message: MessageEvent<BridgeRequest>) => {
          const request = message.data;
          if (!request) return;
          if (request.type === "shortcut" && request.shortcut === "command_palette") {
            if (request.session_nonce === sessionRef.current?.session_nonce) window.dispatchEvent(new Event("control-deck:command-palette"));
            return;
          }
          // 画面の殻への合図。権限の要る操作ではないので、応答も承認も無い（上の近道と同じ扱い）。
          if (request.type === "shell") {
            if (request.session_nonce !== sessionRef.current?.session_nonce) return;
            if (request.action === "own_top_bar") setOwnTopBar(true);
            if (request.action === "host_top_bar") setOwnTopBar(false);
            if (request.action === "menu") shellRef.current?.openNav();
            return;
          }
          if (typeof request.id !== "string" || typeof request.method !== "string") return;
          // SonicForge 0.6.37・MediaForge 0.33.24 は書き出しを複数形の名前で呼ぶ（ホストの口は単数形）。
          // 未登録の名前は断られ、書き出しが全部失敗していた（2026-11-29 の棚卸しで発見）。同じ口へ読み替える。
          const alias = BRIDGE_METHOD_ALIASES[request.method];
          if (alias) request.method = alias;
          if (request.session_nonce !== sessionRef.current?.session_nonce) {
            channel.port1.postMessage({ type: "response", id: request.id, ok: false, error: { code: "invalid_session", message: "Bridge sessionが一致しません" } });
            return;
          }
          const activeSession = sessionRef.current;
          if (!activeSession) return;
          void executeRef.current(request, activeSession).then((result) => {
            channel.port1.postMessage({ type: "response", id: request.id, ok: true, result });
          }).catch((reason) => {
            channel.port1.postMessage({ type: "response", id: request.id, ok: false, error: bridgeError(reason) });
          });
        };
        channel.port1.start();
        frameWindow?.postMessage({
          type: "control-deck-host.connected",
          bridge_version: "1.0",
          session_nonce: session.session_nonce,
          theme: themeTokensRef.current,
        }, "*", [channel.port2]);
        setConnection("ready");
        setError("");
        channel.port1.postMessage({ type: "event", event: "route.changed", data: { path: routePath || "/" } });
        channel.port1.postMessage({ type: "event", event: "visibility.changed", data: { visible: document.visibilityState === "visible" } });
        channel.port1.postMessage({ type: "event", event: "locale.changed", data: { locale: themeTokensRef.current.locale } });
        channel.port1.postMessage({ type: "event", event: "safe_area.changed", data: themeTokensRef.current.safe_area });
        window.clearTimeout(timeout);
        refreshTimer = window.setInterval(() => {
          void openAddonBridge(addon.id, contribution.id).then((fresh) => {
            if (disposed) return;
            sessionRef.current = fresh;
            sendEvent("session.updated", { session_nonce: fresh.session_nonce, expires_in: fresh.expires_in });
          });
        }, 8 * 60_000);
      } catch (reason) {
        if (!disposed) {
          setConnection("error");
          setError(bridgeError(reason).message);
        }
      }
    };
    window.addEventListener("message", connect);
    return () => {
      disposed = true;
      window.clearTimeout(timeout);
      window.clearInterval(refreshTimer);
      window.removeEventListener("message", connect);
      portRef.current?.close();
      portRef.current = null;
      sessionRef.current = null;
    };
  }, [addon.id, connectionKey, contribution.id, sendEvent]);

  useEffect(() => sendEvent("theme.changed", themeTokens), [sendEvent, themeTokens]);
  useEffect(() => sendEvent("safe_area.changed", themeTokens.safe_area), [sendEvent, themeTokens.safe_area]);
  useEffect(() => sendEvent("shell.changed", { top_bar: full ? "addon" : "host" }), [full, sendEvent]);
  useEffect(() => {
    sendEvent("locale.changed", { locale: themeTokens.locale });
  }, [sendEvent, themeTokens.locale]);
  useEffect(() => {
    if (addon.state === "disable_pending") sendEvent("disable.pending", { grace_ms: 2_000 });
  }, [addon.state, sendEvent]);
  useEffect(() => () => {
    for (const timer of jobSubscriptions.current.values()) window.clearInterval(timer);
    jobSubscriptions.current.clear();
  }, []);
  useEffect(() => {
    const changed = () => sendEvent("visibility.changed", { visible: document.visibilityState === "visible" });
    changed();
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, [sendEvent]);
  useEffect(() => sendEvent("route.changed", { path: routePath || "/" }), [routePath, sendEvent]);

  /* 借りている画面を見ている間は、動かしている機械を自動で眠らせない（相手は「10 分以内に使った」で数える）。相手は、枠の中の読むだけの通信
     （GET・開いたままの流れ）を数えないので、見えている間だけ、ここから軽い頼み（HEAD）を送る: つながったとき・見える所へ戻ったとき・4 分おき。 */
  useEffect(() => {
    if (!away || connection !== "ready") return;
    const seen = () => {
      if (document.visibilityState === "visible") void fetch(`/addon-frame/${encodeURIComponent(addon.id)}/`, { method: "HEAD", credentials: "same-origin" }).catch(() => undefined);
    };
    seen();
    const timer = window.setInterval(seen, 240_000);
    document.addEventListener("visibilitychange", seen);
    return () => { window.clearInterval(timer); document.removeEventListener("visibilitychange", seen); };
  }, [addon.id, away, connection]);

  const retry = () => {
    initialPath.current = entryPath(routePath, contribution.path);
    setConnection("connecting");
    setOwnTopBar(false);
    setError("");
    setConnectionKey((value) => value + 1);
  };
  const retryRef = useRef(retry);
  retryRef.current = retry;
  const connectionRef = useRef(connection);
  connectionRef.current = connection;
  useEffect(() => {
    if (back > 0 && (unlinkedRef.current || connectionRef.current === "timeout" || connectionRef.current === "error")) retryRef.current();
  }, [back]);

  const finishFileRequest = async (path: string) => {
    if (!fileRequest) return;
    const kind = fileRequest.purpose === "pick" ? "read" : "export";
    setFileRequest(null);
    try {
      let grant;
      if (away && filesAway) {
        grant = await api<Awaited<ReturnType<typeof createAddonFileGrant>>>(`/addons/${encodeURIComponent(addon.id)}/file-grants`, { method: "POST", json: { path, kind } });
      } else {
        grant = await createAddonFileGrant(addon.id, path, kind);
        if (away) {
          // Add-on は相手の機械で引き替えるので、相手で通じる許可に替える（読む物は、ここで送る）
          setPassing(kind === "read" ? `${away.name} へ送っています…` : "");
          grant = await passAddonGrant(addon.id, grant.grant_id);
          if (kind === "export") show(`書き出した物は、この機械の選んだフォルダへ届きます`, "info");
        }
      }
      fileRequest.resolve({
        grant_id: grant.grant_id,
        name: fileRequest.suggestedName ?? grant.name,
        kind: fileRequest.mode,
        expires_at: grant.expires_at,
      });
    } catch (reason) {
      if (reason instanceof Error) show(reason.message, "error");       // 送れない理由（手元の機械とみなしていない・大きすぎる…）は、Add-on でなく人に出す
      fileRequest.reject(reason instanceof Error ? reason : new Error("grant_create_failed"));
    } finally {
      setPassing("");
    }
  };

  return <div className="flex h-full min-h-0 flex-col" style={{ backgroundColor: themeTokens.bg }}>
    {/* 拡張機能は自分のheaderに題名と操作を1行で持つ。hostが同じ題名でもう1行使うと、
        狭い画面ではそれだけで縦が埋まる。言うことがあるときだけ出す。
        権限と状態は設定の拡張機能ページから引き続き見られる。 */}
    {notice && <header className={`flex min-h-10 shrink-0 items-center gap-2 border-b px-4 text-xs ${full ? "box-content safe-top" : ""}`} style={{ borderColor: themeTokens.border, color: themeTokens.text }}>
      <span className="min-w-0 flex-1 truncate font-medium">{title}</span>
      {capturing && <span className="rounded-full bg-red-100 px-2 py-1 text-[10px] font-semibold text-red-800" title="この画面がマイクを使っています">🎤 録音中</span>}
      {pending.length > 0 && <button
        onClick={() => navigate(`/settings?extension=${encodeURIComponent(addon.id)}`)}
        title={`未許可: ${pending.join(", ")}`}
        className="rounded-full bg-amber-100 px-2 py-1 text-[10px] font-semibold text-amber-800"
      >権限の承認が必要</button>}
      {busy && <span className="rounded-full bg-amber-100 px-2 py-1 text-[10px] font-semibold text-amber-800" title="今離れると失う作業があります">処理中</span>}
      {addon.state === "healthy" ? null : <button aria-label={`状態詳細: ${addonStateMessage(addon.state)}`} onClick={() => navigate(`/settings?extension=${encodeURIComponent(addon.id)}`)}><AddonStatusChip state={addon.state} /></button>}
    </header>}
    <div className="relative min-h-0 flex-1">
      {connection !== "ready" && <div className="absolute inset-0 z-10 grid place-items-center p-6" style={{ backgroundColor: themeTokens.bg, color: themeTokens.text }}>
        {connection === "connecting" ? <div className="w-full max-w-sm animate-pulse space-y-3" aria-label="拡張機能を接続中"><div className="h-8 w-2/3 rounded-xl" style={{ backgroundColor: themeTokens.surface }} /><div className="h-32 rounded-2xl" style={{ backgroundColor: themeTokens.surface }} /><p className="text-center text-xs" style={{ color: themeTokens.muted }}>拡張機能へ安全に接続しています…</p></div> : <div className="max-w-sm rounded-2xl border p-5 text-center" style={{ borderColor: themeTokens.border, backgroundColor: themeTokens.surface }}><h2 className="font-semibold">拡張画面を表示できません</h2><p className="mt-2 text-sm" style={{ color: themeTokens.muted }}>{connection === "timeout" ? "8秒以内に応答がありませんでした。serviceと設定を確認してください。" : error || addonStateMessage(addon.state)}</p><div className="mt-4 flex justify-center gap-2"><button onClick={retry} className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white">再試行</button><button onClick={() => navigate(`/settings?extension=${encodeURIComponent(addon.id)}`)} className="min-h-11 rounded-xl px-4 text-sm">設定を開く</button></div></div>}
      </div>}
      <iframe
        key={`${viewIdentity}:${connectionKey}`}
        ref={iframeRef}
        title={`${addon.name} — ${contribution.id}`}
        src={frameSrc}
        sandbox="allow-scripts allow-forms allow-popups allow-downloads"
        allow="fullscreen" // 利用者が押したときだけ、ブラウザの全画面にできる（再生・鑑賞の画面）
        onLoad={() => { unlinkedRef.current = !askedRef.current; askedRef.current = false; }}
        className={`h-full w-full border-0 ${connection === "ready" ? "visible" : "invisible"}`}
      />
    </div>
    {passing && <p role="status" data-testid="addon-passing" className="shrink-0 border-t px-4 py-2 text-center text-xs" style={{ borderColor: themeTokens.border, color: themeTokens.text }}>{passing}</p>}
    {fileRequest && <FilePicker key={filesAway ? runs.id : ""} mode={fileRequest.mode} title={fileRequest.title} machine={filesAway ? runs : HERE} onSelect={finishFileRequest} onClose={() => { fileRequest.reject(new Error("picker_canceled")); setFileRequest(null); }}
      top={away && <select aria-label="どの機械のファイルか" value={filesAway ? "away" : "here"} onChange={(event) => setFilesAway(event.target.value === "away")}
        className="h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-base dark:border-zinc-700 dark:bg-zinc-950 sm:text-sm">
        <option value="here">この機械</option><option value="away">{away.name}</option></select>} />}
    {projectRequest && <BottomSheet title={away ? `${projectRequest.title}（${away.name}）` : projectRequest.title} onClose={() => { projectRequest.reject(new Error("picker_canceled")); setProjectRequest(null); }}>
      <div className="space-y-2">{projects.isLoading && <p className="text-sm text-zinc-400">プロジェクトを読み込んでいます…</p>}{projects.isError && <p className="text-sm text-red-500">プロジェクトを取得できませんでした</p>}{projects.data?.map((project) => <button key={project.id} onClick={() => { projectRequest.resolve({ project_id: project.id, name: project.name }); setProjectRequest(null); }} className="min-h-12 w-full rounded-xl border border-zinc-200 px-3 text-left dark:border-zinc-700"><span className="block text-sm font-medium">{project.name}</span><span className="block truncate text-xs text-zinc-400">{project.description || project.id}</span></button>)}</div>
    </BottomSheet>}
    {jobId && <BottomSheet title="ジョブ詳細" onClose={() => setJobId(null)}><div className="space-y-3">{job.isLoading && <p className="text-sm text-zinc-400">ジョブを確認しています…</p>}{job.isError && <p className="text-sm text-red-500">ジョブを表示できません</p>}{job.data && <><p className="font-mono text-xs text-zinc-400">{jobId}</p><p className="text-sm font-semibold">{String(job.data.status ?? "unknown")}</p>{job.data.progress && <pre className="overflow-x-auto rounded-xl bg-zinc-50 p-3 text-xs dark:bg-zinc-950">{JSON.stringify(job.data.progress, null, 2)}</pre>}</>}</div></BottomSheet>}
  </div>;
}

export function AddonCompanion({ addon }: { addon: EffectiveAddon }) {
  const navigate = useNavigate();
  return <div className="mx-auto max-w-lg space-y-4 p-4"><section className="rounded-2xl border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900"><div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold">{addon.name}</h2><AddonStatusChip state={addon.state} /></div><p className="mt-2 text-sm text-zinc-500">{addon.health?.message || addonStateMessage(addon.state)}</p><p className="mt-4 rounded-xl bg-zinc-50 p-3 text-xs text-zinc-500 dark:bg-zinc-950">この拡張機能の作業画面はデスクトップ向けです。モバイルでは状態とセットアップを確認できます。</p>{addon.health?.setup && addon.health.setup.length > 0 && <ul className="mt-4 space-y-2">{addon.health.setup.map((item) => <li key={item.id} className="rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-700">{item.label} · {item.state}</li>)}</ul>}<button onClick={() => navigate(`/settings?extension=${encodeURIComponent(addon.id)}`)} className="mt-4 min-h-11 w-full rounded-xl bg-accent-600 px-4 text-sm font-semibold text-white">権限・詳細を開く</button></section></div>;
}
