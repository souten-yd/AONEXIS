import { HERE, useMachine, type Machine } from "./machine";

/** Project Lab「声と立ち絵」（backend/app/project_lab/cast_*.py）。docs/project-lab-cast.md */
export type CastStatus = "idle" | "draft" | "submitted" | "working" | "review" | "done";
export type CastFix = "match" | "image" | "voice" | "both" | "either";

export interface CastPerson {
  id: string;
  name: string;
  group: string;
  role: string;
  profile: string;
  look: string;
  personality: string;
  speech_style: string;
  caption: string;
  ref_text: string;
  gender: string;
  age: number | null;
  image: string;
  lines: string;
  voice_audio: string;
  origin: "new" | "existing";
}

export interface CastJob { kind: string; state: "queued" | "running"; at?: string; started_at?: string }
export interface CastByTag { by: "llm" | "rule" | "user" | "vlm"; model?: string; fallback?: string }

export interface VoiceCandidate {
  index: number; seed: number; status: string; sec: number | null; f0: number | null;
  violations: string[]; cer: number | null; asset_id: string | null; file: string | null; star: boolean;
}
export interface TrialLine {
  key: string; text: string; status: string; cer: number | null; added_ratio: number | null;
  reason: string | null; spoken_sec: number | null; file: string | null;
}
export interface VoiceFlow {
  stage: "idle" | "design" | "select" | "trial" | "adopted";
  job: CastJob | null; error: string | null; failed_kind?: string | null;
  round: number; notes: string[]; candidates: VoiceCandidate[]; chosen: number | null; recommended: number | null;
  caption_used?: string; caption_by?: CastByTag; reason?: string; readings: string[]; variant: number;
  trial?: null | {
    voice_name: string; voice_id: string; lines: TrialLine[]; excluded: { text: string; reason: string }[];
    ok_count: number | null; rejected_count: number | null; candidate: number; variant: number; readings: string[];
  };
}
export interface ImageCandidate { index: number; seed: number; asset_id: string; file: string; star: boolean }
export interface ImageFlow {
  stage: "idle" | "generate" | "select" | "picked" | "adopted";
  job: CastJob | null; error: string | null; round: number; notes: string[]; candidates: ImageCandidate[];
  chosen: number | null; prompt: string; prompt_by?: CastByTag; mode: "edit" | "generate"; skipped?: number;
}
export interface DescribeFlow {
  stage: "idle" | "describe" | "ready" | "done"; job: CastJob | null; error: string | null;
  caption: string; ref_text: string; by?: CastByTag;
}

export interface CastRequest {
  rid: string | null; at: string; fix: CastFix; gender: string; age: number | null; note: string;
  image_prompt: string; locked: boolean;
}
export interface CastHistory { kind: string; at: string; [key: string]: unknown }

export interface CastPersonView {
  person: CastPerson;
  status: CastStatus;
  has_error: boolean;
  request: CastRequest | null;
  flow: { voice?: VoiceFlow; image?: ImageFlow; describe?: DescribeFlow };
  current: {
    image?: { file: string; at: string };
    voice?: { voice_name: string; voice_id: string; sample: string; lines: { text: string; file: string }[]; at: string; version?: number };
  };
  result: { done?: boolean; at?: string; summary?: string } | null;
  history: CastHistory[];
  lines: { text: string; audio: string }[];
  warnings: { field: string; text: string }[];
  all_rejected: boolean;
  display_image: string;
  display_voice: string;
  preset?: VoicePreset | null;
  lines_summary?: LinesSummary | null;
  /** 声を採用し直したのに台詞が前の声のまま／まとめての「台詞を作る」の対象か（backend の cast_presets.todo_why） */
  lines_stale?: boolean;
  needs_lines?: boolean;
  queue?: CastQueue;
}

export interface PresetVersion {
  version: number; at: string; voice_name: string; voice_id: string; sample: string;
  lines: { text: string; file: string }[]; caption: string; ref_text: string; seed: number | null; round: number | null;
}
export interface VoicePreset extends PresetVersion {
  id: string; name: string; candidate: number | null; gender: string; age: number | null; readings: string[];
  caption_source: { by?: string; model?: string }; engine: { engine?: string; model?: string; revision?: string };
  previous: PresetVersion[]; reregistered_at?: string; imported?: boolean;
}
export type PresetSonicState = "present" | "missing" | "name_conflict";

export interface LineRow {
  id: string; stem: string; text: string; kind?: string; status: "ok" | "review" | "skipped" | "pending";
  cer: number | null; added_ratio: number | null; spoken_sec: number | null; attempts: number; reason: string | null; file: string;
  /** 取り込んだ・聞き取り直した評価（ASR）。聞こえた文と誤読の箇所（正→聞） */
  heard?: string; misread?: string[];
  /** 人が聞いて「これでよい」にした印（元の判定は prev_*） */
  accepted?: { by: string; at: string; prev_status: string; prev_reason: string | null };
}
export interface LinesSummary {
  ok: number; review: number; skipped: number; pending: number; total: number; version?: number | null; at: string | null; complete: boolean;
  progress: { done: number; total: number } | null; job: CastJob | null; error: string | null;
}
export interface LinesReport { report: { version?: number; at?: string; complete?: boolean; rows: LineRow[] } | null; summary: LinesSummary | null; readings: string[] }

export type BulkAction = "review" | "rebuild" | "asr" | "todo";
export type TodoWhy = "stale" | "missing" | "incomplete";
export interface AllLinesPerson {
  id: string; name: string; ok: number; review: number; skipped: number; pending: number; total: number;
  has_voice: boolean; version: number | null; imported_voice: boolean; evaluated_at: string | null; has_report: boolean; stale: boolean;
  job: { kind: string; state: "queued" | "running" } | null; progress: { done: number; total: number } | null; error: string | null;
}
export interface AllLines {
  people: AllLinesPerson[];
  total: { ok: number; review: number; skipped: number; pending: number; total: number; people: number; with_voice: number; with_review: number; working: number; stale: number };
  voice_prefix: string;
}
export interface BulkPlan {
  action: BulkAction; people: { id: string; name: string; rows: number; why?: TodoWhy }[]; excluded: { id: string; name: string; reason: string }[];
  rows: number; seconds: number; seconds_per_line: number; first_time?: boolean; queued?: { id: string; kind: string }[];
}
export type AddonState = { ok: boolean; state: "ok" | "missing" | "disabled" | "unavailable" };
/** Project Lab の帯・一覧の大きなボタン用の軽い要約（GET …/cast/summary。読むだけ） */
export interface CastSummary {
  project_name: string;
  addons: { sonic: AddonState; media: AddonState };
  people: number; with_voice: number; review: number; errors: number; working: number;
  lines: {
    first_time: boolean;
    todo: { people: number; rows: number; seconds: number; stale: number; missing: number; incomplete: number; names: string[] };
    review_rows: number; review_people: number;
    running: null | { people_total: number; people_done: number; current: { id: string; name: string; done: number; total: number } };
  };
}
export interface CastSettings { llm_model: string; voice_prefix: string; auto_lines_after_adopt: boolean }
export interface VoiceImportResult {
  prefix: string; imported: { id: string; voice_name: string; rows: number }[]; missing: string[]; ambiguous: string[]; has_preset: string[];
}

export interface CastQueue {
  pending: { project: string; id: string; kind: string }[];
  current: { project: string; id: string; kind: string; started_at: string; step: string } | null;
  waiting: number;
}

export interface CastOverview {
  people: CastPersonView[];
  counts: Partial<Record<CastStatus, number>>;
  review_count: number;
  presets: VoicePreset[];
  queue: CastQueue;
  gpu: { vram_used_bytes: number | null; vram_total_bytes: number | null; utilization_percent: number | null; free_bytes: number | null } | null;
}

export interface NewPersonInput {
  id: string; name: string; gender: string; age: number | null; role: string;
  personality: string; look: string; speech_style: string; profile: string;
}

const base = (project: string) => `/project-lab/projects/${encodeURIComponent(project)}/cast`;
const person = (project: string, id: string) => `${base(project)}/people/${encodeURIComponent(id)}`;

/** その機械の「声と立ち絵」。 */
const castOn = ({ api, url }: Machine) => {
  const post = <T = CastPersonView>(path: string, json: unknown = {}) => api<T>(path, { method: "POST", json });
  const put = <T = CastPersonView>(path: string, json: unknown) => api<T>(path, { method: "PUT", json });
  return {
    overview: (project: string) => api<CastOverview>(base(project)),
    person: (project: string, id: string) => api<CastPersonView>(person(project, id)),
    // 作り直しは同じ名前のファイルへ上書きするので、v（採用の時刻・asset_id など）を付けて古い絵・音を出さない（2026-12-09）
    fileUrl: (project: string, path: string, v?: string | number | null) =>
      url(`${base(project)}/file?path=${encodeURIComponent(path)}${v ? `&v=${encodeURIComponent(String(v))}` : ""}`),
    importCandidates: (project: string) => api<{ items: { path: string; people: number }[] }>(`${base(project)}/import-candidates`),
    importCast: (project: string, path: string) => post<{ imported: number }>(`${base(project)}/import`, { path }),
    newPerson: (project: string, body: NewPersonInput) => post<CastPerson>(`${base(project)}/people`, body),
    editPerson: (project: string, id: string, body: Partial<Pick<CastPerson, "caption" | "ref_text" | "look" | "profile" | "name">>) =>
      put(person(project, id), body),
    presetStatus: (project: string) => api<{ ok: boolean; reason?: string; status: Record<string, PresetSonicState> }>(`${base(project)}/presets/sonic-status`),
    lines: (project: string, id: string) => api<LinesReport>(`${person(project, id)}/lines`),
    linesRebuild: (project: string, id: string, body: { only?: string[]; readings?: string[] } = {}) => post(`${person(project, id)}/lines/rebuild`, body),
    allLines: (project: string) => api<AllLines>(`${base(project)}/lines/overview`),
    bulkPlan: (project: string, action: BulkAction, ids: string[] | null = null) => post<BulkPlan>(`${base(project)}/lines/bulk/plan`, { action, ids }),
    bulkStart: (project: string, action: BulkAction, ids: string[] | null = null) => post<BulkPlan>(`${base(project)}/lines/bulk`, { action, ids }),
    bulkCancel: (project: string) => post<{ stopped: number }>(`${base(project)}/lines/bulk/cancel`),
    importVoices: (project: string, ids: string[] | null, prefix: string) => post<VoiceImportResult>(`${base(project)}/voices/import`, { ids, prefix }),
    linesAccept: (project: string, id: string, stem: string) => post(`${person(project, id)}/lines/${encodeURIComponent(stem)}/accept`),
    linesAcceptUndo: (project: string, id: string, stem: string) => post(`${person(project, id)}/lines/${encodeURIComponent(stem)}/accept/undo`),
    linesCancel: (project: string, id: string) => post(`${person(project, id)}/lines/cancel`),
    reregister: (project: string, id: string) => post(`${person(project, id)}/voice/reregister`),
    summary: (project: string) => api<CastSummary>(`${base(project)}/summary`),
    settings: (project: string) => api<CastSettings>(`${base(project)}/settings`),
    saveSettings: (project: string, body: Partial<Pick<CastSettings, "llm_model" | "auto_lines_after_adopt">>) => put<CastSettings>(`${base(project)}/settings`, body),
    saveRequest: (project: string, id: string, body: { fix: CastFix; gender?: string; age?: number | null; note: string; image_prompt: string }) =>
      put(`${person(project, id)}/request`, body),
    submit: (project: string, id: string) => post(`${person(project, id)}/submit`),
    cancel: (project: string, id: string) => post(`${person(project, id)}/cancel`),
    retry: (project: string, id: string, target: "voice" | "image" | "describe" | "lines") => post(`${person(project, id)}/retry`, { target }),
    voice: {
      pick: (p: string, id: string, index: number) => post(`${person(p, id)}/voice/pick`, { index }),
      star: (p: string, id: string, index: number) => post(`${person(p, id)}/voice/star`, { index }),
      other: (p: string, id: string) => post(`${person(p, id)}/voice/other`),
      redo: (p: string, id: string, note: string) => post(`${person(p, id)}/voice/redo`, { note }),
      adopt: (p: string, id: string) => post(`${person(p, id)}/voice/adopt`),
      retrial: (p: string, id: string, mode: "punctuation" | "readings", readings?: string[]) =>
        post(`${person(p, id)}/voice/retrial`, { mode, readings }),
      caption: (p: string, id: string, caption: string) => put(`${person(p, id)}/voice/caption`, { caption }),
    },
    image: {
      pick: (p: string, id: string, index: number) => post(`${person(p, id)}/image/pick`, { index }),
      star: (p: string, id: string, index: number) => post(`${person(p, id)}/image/star`, { index }),
      other: (p: string, id: string) => post(`${person(p, id)}/image/other`),
      redo: (p: string, id: string, note: string, prompt?: string) => post(`${person(p, id)}/image/redo`, { note, prompt }),
      adopt: (p: string, id: string) => post(`${person(p, id)}/image/adopt`),
      prompt: (p: string, id: string, prompt: string) => put(`${person(p, id)}/image/prompt`, { prompt }),
    },
    describe: {
      save: (p: string, id: string, caption: string, ref_text: string) => put(`${person(p, id)}/describe`, { caption, ref_text }),
      redo: (p: string, id: string) => post(`${person(p, id)}/describe/redo`),
      confirm: (p: string, id: string) => post(`${person(p, id)}/describe/confirm`),
    },
  };
};

const made = new Map<string, ReturnType<typeof castOn>>();
const castFor = (machine: Machine) => made.get(machine.id) ?? made.set(machine.id, castOn(machine)).get(machine.id)!;
/** 手元の物（設定・モデルの画面）。Project Lab の中では useCastApi() を使う。 */
export const castApi = castFor(HERE);
export const useCastApi = () => castFor(useMachine());
