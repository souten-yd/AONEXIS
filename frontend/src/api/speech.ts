/** TTS / ASR のエンジン（Models の「TTS / ASR」タブ）。 */
import { ApiError, api } from "./client";

export type SpeechKind = "asr" | "tts";
export interface SpeechArchive {
  path: string; complete: boolean; git: Record<string, boolean>;
  model_files: number; model_files_total: number; missing: string[]; wheels: string[]; bytes: number; error: string;
}
export interface SpeechEngine {
  id: string; name: string; kind: SpeechKind; summary: string;
  ready: boolean; installed: boolean; installing: boolean; job_id: string | null; language?: string;
  runtime: string; model: string; model_bytes: number; storage: string; error: string;
  reference?: boolean;
  /** 新しい版があるときだけ（保存した確認の結果） */
  update?: { available: boolean; bytes: number; components: { id: string; label: string; apply_supported: boolean; bytes: number }[] } | null;
  voices?: string[]; languages?: string[]; license?: string; archive?: SpeechArchive;
  /** ASR の版の選択（旧版の保管・直近の評価・既定の印）。版のカードはエンジンのカードに集めている */
  component?: string | null; versions?: SpeechModelVersion[];
  evaluation?: { version: string; ok: boolean; reasons: string[]; at: number } | null; is_default?: boolean;
}
/** 音声入力のフィルター（Models の TTS / ASR → ASR の設定） */
export interface InputFilter {
  enabled: boolean; preset: "recommended" | "noisy" | "quiet" | "custom";
  vad: boolean; vad_threshold: number; min_speech_ms: number; min_level_db: number;
  denoise: "off" | "gtcrn"; highpass: boolean;
  mic_sensitivity: number; turn_end_ms: number; browser_processing: boolean;
}
export type VoiceGender = "unspecified" | "female" | "male";

export interface SpeechSettings {
  asr: string; tts: string;
  irodori_gender: VoiceGender; irodori_cpu_gender: VoiceGender;
  irodori_speed: number; irodori_steps: number; irodori_style: string;
  irodori_cpu_speed: number; irodori_cpu_steps: number; irodori_cpu_style: string;
  tts_voice: string; tts_speed: number; tts_steps: number; tts_language: "auto" | "ja" | "en";
  whisper_language: "ja" | "en" | "auto";
  /** Haas-ja v1.5 の出力: verbatim は聞こえたまま・intended は言いたかった形に整える */
  haas15_mode: "verbatim" | "intended";
  input_filter: InputFilter;
}
export interface SpeechEngines {
  selected: SpeechSettings;
  engines: SpeechEngine[];
  active_asr: string | null;
  filter: { ready: boolean; gate: { passed: number; no_speech: number; too_quiet: number };
    presets: Record<string, Partial<InputFilter>>; ranges: Record<string, [number, number]> };
}
/** 設定を変える（変える項目だけ。入力フィルターも変える項目だけ送る） */
export const saveSpeechSettings = (values: Partial<Omit<SpeechSettings, "input_filter">> & { input_filter?: Partial<InputFilter> }) =>
  api<SpeechEngines>("/speech/engines", { method: "PUT", json: values });

export const getSpeechEngines = () => api<SpeechEngines>("/speech/engines");
export const selectSpeechEngine = (kind: SpeechKind, engine: string) =>
  api<SpeechEngines>("/speech/engines", { method: "PUT", json: { [kind]: engine } });
/** 読み上げの既定の声・速さ（AI アシスタントの TTS 返答・会話モードが使う） */
export const saveSpeechDefaults = (values: { tts_voice?: string; tts_speed?: number }) =>
  api<SpeechEngines>("/speech/engines", { method: "PUT", json: values });
/** エンジンを外す（Supertonic 3 は実行環境だけ。保管庫は残す） */
export const uninstallSpeechEngine = (id: string) =>
  api<SpeechEngines>(`/speech/engines/${encodeURIComponent(id)}/uninstall`, { method: "POST", json: {} });

export const installSpeechEngine = (id: string) =>
  api<{ job_id: string; reused: boolean }>(`/speech/engines/${encodeURIComponent(id)}/install-jobs`, { method: "POST", json: {} });

/** 選んだ TTS で WAV を作る。音声は JSON ではないので api() を通さずに取る（エラーは同じ形で返す）。 */
/** voice・speed を省くと Models の TTS で選んだ既定の声・速さ */
export async function synthesizeSpeech(body: { text: string; voice?: string; lang: string; speed?: number }): Promise<Blob> {
  const res = await fetch("/api/v1/speech/tts", {
    method: "POST", credentials: "same-origin",
    headers: { "X-Requested-With": "ControlDeck", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `エラー (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch { /* JSON でない */ }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

export const setIrodoriReference = (source: { project: string; person: string; version: number } | null, native = false) =>
  api<SpeechEngines>(`/speech/${native ? "irodori-cpu" : "irodori"}/reference`, source
    ? { method: "PUT", json: { ...source, rights_confirmed: true } }
    : { method: "DELETE" });

export const uploadIrodoriReference = (file: File, native = false) => {
  const body = new FormData();
  body.append("audio", file);
  body.append("rights_confirmed", "true");
  return api<SpeechEngines>(`/speech/${native ? "irodori-cpu" : "irodori"}/reference`, { method: "POST", body });
};

/** ASR・TTS の更新（部品ごとの確認・更新・巻き戻し・自動更新）。 */
export interface SpeechUpdateComponent {
  id: string; label: string; kind: SpeechKind; engines: string[]; source: string;
  installed: boolean; apply_supported: boolean; checked: boolean; available: boolean;
  current: string; latest: string; bytes: number; note: string; error: string; can_rollback: boolean;
  /** 直近の手元の評価（落ちた版は入れず、理由を出す） */
  evaluation: { version: string; ok: boolean; reasons: string[]; at: number } | null;
  /** 新しい世代（別のリポジトリ）。形式が同じ物だけ評価つきで自動に入れる。違う物は印だけ */
  successor: { text: string; auto: boolean; newest: SuccessorCandidate; others: SuccessorCandidate[] } | null;
  /** 入っている版（旧版は消さずに残す。選べる） */
  versions: SpeechModelVersion[];
}
export interface SuccessorCandidate {
  repo: string; version: string; owner: string; updated: string; same_format: boolean | null; reason: string; uncensored: boolean; newest: boolean;
}
export interface SpeechModelVersion {
  key: string; repo: string; revision: string; active: boolean; default: boolean; bytes: number; kept_at: number;
  evaluation: { version: string; ok: boolean; reasons: string[]; at: number } | null;
}
export interface SpeechUpdateResult { id: string; name: string; before: string; after: string; status: "updated" | "current" | "failed" | "rejected"; message: string }
export interface SpeechUpdates {
  checked_at: number; components: SpeechUpdateComponent[];
  auto: { enabled: boolean; time: string; running: boolean;
    last: { started_at?: number; finished_at?: number | null; trigger?: string; results?: SpeechUpdateResult[] } };
}
export const getSpeechUpdates = () => api<SpeechUpdates>("/speech/updates");
export const checkSpeechUpdates = () => api<SpeechUpdates>("/speech/updates/check", { method: "POST", json: {} });
export const runSpeechUpdates = (components?: string[]) =>
  api<{ job_id: string }>("/speech/updates/run-jobs", { method: "POST", json: components ? { components } : {} });
export const rollbackSpeechUpdate = (id: string) =>
  api<SpeechUpdates>(`/speech/updates/${encodeURIComponent(id)}/rollback`, { method: "POST", json: {} });
export const saveSpeechAutoUpdate = (patch: { enabled?: boolean; time?: string }) =>
  api<SpeechUpdates>("/speech/updates/auto", { method: "PUT", json: patch });
export const activateSpeechVersion = (id: string, key: string) =>
  api<SpeechUpdates>(`/speech/updates/${encodeURIComponent(id)}/versions/${encodeURIComponent(key)}/activate`, { method: "POST", json: {} });
export const deleteSpeechVersion = (id: string, key: string) =>
  api<SpeechUpdates>(`/speech/updates/${encodeURIComponent(id)}/versions/${encodeURIComponent(key)}`, { method: "DELETE" });
/** Haas-ja v1.5 を v1.0 と同じ入力で比べて評価する（結果は v1.5 のカードに出る） */
export const evaluateHaas15 = () => api<{ job_id: string }>("/speech/engines/haas-v15/evaluate-jobs", { method: "POST", json: {} });
