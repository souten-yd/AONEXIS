import { useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useCastApi, type BulkAction, type CastOverview, type CastPersonView, type CastSummary, type PresetSonicState, type VoicePreset } from "../../../api/projectCast";
import { ExpertSwitch, useExpert } from "../../../components/ExpertSwitch";
import { BottomSheet } from "../../../components/ui";
import { useToasts } from "../../../stores";
import { IrodoriNotes, JOB_LABEL, More, PlayButton, inputClass, primaryButtonClass, secondaryButtonClass } from "./castParts";

function gb(bytes: number | null | undefined): string {
  return bytes == null ? "不明" : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}
type Show = (m: string, kind?: "error") => void;

const SONIC_LABEL: Record<PresetSonicState, string> = {
  present: "SonicForge にあります", missing: "SonicForge にありません", name_conflict: "同じ名前の別の声があります",
};

/** 採用した声の正本（.controldeck/cast/presets）。開いたときだけ SonicForge の声の一覧と突き合わせる。 */
function PresetsBox({ project, presets, canRun, show, onChanged }: {
  project: string; presets: VoicePreset[]; canRun: boolean; show: Show; onChanged: () => void;
}) {
  const castApi = useCastApi();
  const opened = true;
  const status = useQuery({ queryKey: ["project-cast-presets-status", project], queryFn: () => castApi.presetStatus(project), enabled: opened && canRun });
  const again = useMutation({
    mutationFn: (id: string) => castApi.reregister(project, id),
    onSuccess: () => { show("登録し直しを作業列へ入れました"); onChanged(); void status.refetch(); },
    onError: (e) => show(e instanceof Error ? e.message : "登録し直せません", "error"),
  });
  return (
    <div data-testid="presets-box">
      <p className="mt-1 text-xs text-zinc-500">採用した声の正本です。SonicForge の声が消えても、保管した見本の音から作り直せます。</p>
      {opened && status.data && !status.data.ok && <p className="mt-1 text-xs text-amber-700">SonicForge を確かめられません: {status.data.reason}</p>}
      <ul className="mt-2 space-y-3">
        {presets.map((p) => {
          const state = status.data?.ok ? status.data.status[p.id] : undefined;
          return (
            <li key={p.id} className="space-y-1 border-t border-zinc-100 pt-2 first:border-t-0 first:pt-0 dark:border-zinc-800" data-testid="preset-row">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="text-sm font-semibold">{p.name}</span>
                <span className="text-xs text-zinc-500">{p.voice_name} · {p.version === 0 ? "取り込んだ声（版 0）" : `版 ${p.version}`} · {p.at?.slice(0, 16).replace("T", " ")}</span>
              </div>
              {p.sample && <PlayButton src={castApi.fileUrl(project, p.sample)} label="見本を聞く" />}
              <div className="flex flex-wrap items-center gap-2 text-xs">
                {canRun && (state
                  ? <span className={state === "present" ? "text-emerald-700 dark:text-emerald-300" : "text-amber-700 dark:text-amber-300"} data-testid="preset-state">{SONIC_LABEL[state]}</span>
                  : <span className="text-zinc-400">{status.isFetching ? "確かめています…" : ""}</span>)}
                {canRun && state === "missing" && (
                  <button type="button" className={secondaryButtonClass} disabled={again.isPending} onClick={() => again.mutate(p.id)}>SonicForge に登録し直す</button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

export function ImportBox({ project, onDone, show }: { project: string; onDone: () => void; show: Show }) {
  const castApi = useCastApi();
  const [path, setPath] = useState("");
  const candidates = useQuery({ queryKey: ["project-cast-import", project], queryFn: () => castApi.importCandidates(project) });
  const items = candidates.data?.items ?? [];
  const chosen = path || items[0]?.path || "";
  const mutation = useMutation({
    mutationFn: () => castApi.importCast(project, chosen.trim()),
    onSuccess: (r) => { show(`${r.imported} 人を取り込みました`); onDone(); },
    onError: (e) => show(e instanceof Error ? e.message : "取り込めません", "error"),
  });
  return (
    <div className="space-y-2">
      {items.length > 0 ? (
        <label className="block text-xs text-zinc-500">プロジェクトの中で見つかった人物の一覧
          <select className={inputClass} value={chosen} onChange={(e) => setPath(e.target.value)}>
            {items.map((item) => <option key={item.path} value={item.path}>{item.path}（{item.people} 人）</option>)}
          </select>
        </label>
      ) : (
        <p className="text-xs text-zinc-500">{candidates.isLoading ? "プロジェクトの中を探しています…" : "人物の一覧（cast.json の形）が見つかりません。下の欄にパスを入れてください。"}</p>
      )}
      <More summary="パスを直接入れる（形は docs/project-lab-cast.md）">
        <input className={inputClass} value={path} placeholder="art/cast.json" onChange={(e) => setPath(e.target.value)} />
      </More>
      <p className="text-[11px] text-zinc-500">参照の声・立ち絵に実在の人の声や絵を使わないでください。</p>
      <button type="button" className={secondaryButtonClass} disabled={mutation.isPending || !chosen.trim()} onClick={() => mutation.mutate()}>取り込む</button>
    </div>
  );
}

export function NewPersonBox({ project, show, onCreated }: { project: string; show: Show; onCreated: (id: string) => void }) {
  const castApi = useCastApi();
  const [f, setF] = useState({ id: "", name: "", gender: "", age: "", role: "", personality: "", look: "", speech_style: "", profile: "" });
  const set = (key: keyof typeof f) => (e: { target: { value: string } }) => setF((cur) => ({ ...cur, [key]: e.target.value }));
  const mutation = useMutation({
    mutationFn: () => castApi.newPerson(project, { ...f, age: f.age ? Number(f.age) : null }),
    onSuccess: (p) => { show("人物を追加しました。年齢・性別・メモを決めて受け付けます"); onCreated(p.id); },
    onError: (e) => show(e instanceof Error ? e.message : "追加できません", "error"),
  });
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs text-zinc-500">ID（英数字）<input className={inputClass} value={f.id} onChange={set("id")} /></label>
        <label className="text-xs text-zinc-500">名前<input className={inputClass} value={f.name} onChange={set("name")} /></label>
        <label className="text-xs text-zinc-500">性別
          <select className={inputClass} value={f.gender} onChange={set("gender")}><option value="">指定なし</option><option>男</option><option>女</option><option>中性</option></select>
        </label>
        <label className="text-xs text-zinc-500">年齢<input className={inputClass} type="number" min={1} max={120} value={f.age} onChange={set("age")} /></label>
      </div>
      <label className="block text-xs text-zinc-500">役<input className={inputClass} value={f.role} onChange={set("role")} /></label>
      <label className="block text-xs text-zinc-500">性格<input className={inputClass} value={f.personality} onChange={set("personality")} /></label>
      <label className="block text-xs text-zinc-500">見た目<input className={inputClass} value={f.look} onChange={set("look")} /></label>
      <label className="block text-xs text-zinc-500">話し方<input className={inputClass} value={f.speech_style} onChange={set("speech_style")} /></label>
      <button type="button" className={primaryButtonClass} disabled={mutation.isPending || !f.id.trim()} onClick={() => mutation.mutate()}>人物を追加</button>
    </div>
  );
}

function ModelSetting({ project, show }: { project: string; show: Show }) {
  const castApi = useCastApi();
  const query = useQuery({ queryKey: ["project-cast", project, "settings"], queryFn: () => castApi.settings(project) });
  const [model, setModel] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: () => castApi.saveSettings(project, { llm_model: (model ?? "").trim() }),
    onSuccess: () => { show("保存しました"); setModel(null); void query.refetch(); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できません", "error"),
  });
  return (
    <div className="space-y-2">
      <label className="block text-xs text-zinc-500">モデル名（空ならゲートウェイが選んだ手元のモデル。止まっていれば呼んだときに載せます）
        <input className={inputClass} value={model ?? query.data?.llm_model ?? ""} onChange={(e) => setModel(e.target.value)} />
      </label>
      <button type="button" className={secondaryButtonClass} disabled={mutation.isPending || model === null} onClick={() => mutation.mutate()}>保存</button>
    </div>
  );
}

/** 声を SonicForge から取り込む（声がまだ無い人をまとめて。版 0・声は作り直さない）。 */
function VoiceImport({ project, people, show, onChanged }: { project: string; people: CastPersonView[]; show: Show; onChanged: () => void }) {
  const castApi = useCastApi();
  const settings = useQuery({ queryKey: ["project-cast", project, "settings"], queryFn: () => castApi.settings(project) });
  const [prefix, setPrefix] = useState<string | null>(null);
  const value = prefix ?? settings.data?.voice_prefix ?? "";
  const without = people.filter((p) => !p.preset).length;
  const mutation = useMutation({
    mutationFn: () => castApi.importVoices(project, null, value.trim()),
    onSuccess: (r) => { show(`取り込んだ声 ${r.imported.length} 人 · 見つからない ${r.missing.length} 人${r.ambiguous.length ? ` · 同名が複数 ${r.ambiguous.length} 人` : ""}`); onChanged(); },
    onError: (e) => show(e instanceof Error ? e.message : "取り込めません", "error"),
  });
  return (
    <div className="space-y-2">
      <label className="block text-xs text-zinc-500">声の名前の決まり（接頭辞 + 人物 id。例: 作品名-irodori-）
        <input className={inputClass} value={value} placeholder="例: demo-irodori-" onChange={(e) => setPrefix(e.target.value)} />
      </label>
      <button type="button" className={secondaryButtonClass} disabled={mutation.isPending || !value.trim()} onClick={() => mutation.mutate()}>声がまだ無い {without} 人を取り込む</button>
      <p className="text-[11px] text-zinc-500">採用した声が無い人だけが対象です。台詞の asr（過去の評価）があれば、そのまま合否に使います（GPU は使いません）。</p>
    </div>
  );
}

function QueuePanel({ data }: { data: CastOverview | undefined }) {
  const expert = useExpert();
  if (!data) return <p className="text-sm text-zinc-500">読み込んでいます…</p>;
  const cur = data.queue.current;
  const gpu = data.gpu;
  return (
    <div className="space-y-1 text-sm" role="status">
      <p>{cur ? `いま: ${JOB_LABEL[cur.kind] ?? cur.kind}（${cur.id}）${cur.step ? ` · ${cur.step}` : ""}` : "いま: なし"}</p>
      <p>待ち {data.queue.waiting} 件（作業は 1 本ずつ）</p>
      {expert && <p className="text-xs text-zinc-500">GPU 空き {gpu ? `${gb(gpu.free_bytes)} / ${gb(gpu.vram_total_bytes)}` : "不明"}</p>}
    </div>
  );
}

function AutoLinesSwitch({ project, show }: { project: string; show: Show }) {
  const castApi = useCastApi();
  const query = useQuery({ queryKey: ["project-cast", project, "settings"], queryFn: () => castApi.settings(project) });
  const mutation = useMutation({
    mutationFn: (value: boolean) => castApi.saveSettings(project, { auto_lines_after_adopt: value }),
    onSuccess: () => { void query.refetch(); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できません", "error"),
  });
  const on = query.data?.auto_lines_after_adopt === true;
  return (
    <button type="button" role="switch" aria-checked={on} aria-label="採用したら台詞も作る" disabled={mutation.isPending || !query.data} onClick={() => mutation.mutate(!on)}
      className="flex min-h-11 w-full items-center justify-between gap-2 rounded-xl px-3 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-800">
      <span>採用したら台詞も作る<span className="block text-[11px] text-zinc-500">切のとき、台詞は一覧の大きなボタンでまとめて作ります</span></span>
      <span className={`relative h-5 w-9 shrink-0 rounded-full ${on ? "bg-accent-600" : "bg-zinc-300 dark:bg-zinc-700"}`}>
        <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${on ? "left-[18px]" : "left-0.5"}`} />
      </span>
    </button>
  );
}

type Page = "menu" | "import" | "new" | "voices" | "presets" | "model" | "irodori" | "queue";
const PAGE_TITLE: Record<Page, string> = {
  menu: "その他", import: "人物を取り込む", new: "新しい人物を作る", voices: "今の声を SonicForge から取り込む", presets: "声のプリセット",
  model: "手元の LLM のモデル", irodori: "Irodori（声のモデル）の注意", queue: "作業の列",
};

function Row({ onClick, children, disabled }: { onClick: () => void; children: ReactNode; disabled?: boolean }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled}
      className="flex min-h-11 w-full items-center justify-between gap-2 rounded-xl px-3 text-left text-sm hover:bg-zinc-50 disabled:opacity-40 dark:hover:bg-zinc-800">
      <span className="min-w-0">{children}</span><span aria-hidden className="text-zinc-400">›</span>
    </button>
  );
}
const Group = ({ title, children }: { title: string; children: ReactNode }) => (
  <div className="mb-2"><p className="px-3 pt-2 text-[11px] font-semibold text-zinc-400">{title}</p>{children}</div>
);

/** 「その他」: 取り込み・新しい人物・声の取り込み・プリセット・まとめての操作・設定。項目を押すと同じシートの中で切り替わる。 */
export function CastOther({ project, data, summary, canRun, onClose, onBulk, onChanged, onCreated, initialPage = "menu" }: {
  project: string; data: CastOverview | undefined; summary: CastSummary | undefined; canRun: boolean; initialPage?: Page;
  onClose: () => void; onBulk: (a: BulkAction) => void; onChanged: () => void; onCreated: (id: string) => void;
}) {
  const show = useToasts((s) => s.show);
  const [page, setPage] = useState<Page>(initialPage);
  const people = data?.people ?? [];
  const review = summary?.lines.review_rows ?? 0;
  const queued = (data?.queue.current ? 1 : 0) + (data?.queue.waiting ?? 0);
  return (
    <BottomSheet title={PAGE_TITLE[page]} onClose={onClose} headerActions={page !== "menu" && (
      <button type="button" onClick={() => setPage("menu")} className="min-h-11 rounded-xl px-2 text-sm text-accent-700 dark:text-accent-300">‹ その他</button>)}>
      <div data-testid={`other-${page}`} className="space-y-2 pb-3">
        {page === "menu" && (
          <>
            {canRun && <Group title="人物"><Row onClick={() => setPage("import")}>人物を取り込む</Row><Row onClick={() => setPage("new")}>新しい人物を作る</Row></Group>}
            {canRun && <Group title="声"><Row onClick={() => setPage("voices")}>今の声を SonicForge から取り込む</Row></Group>}
            {(data?.presets.length ?? 0) > 0 && <Group title="声"><Row onClick={() => setPage("presets")}>声のプリセット（{data?.presets.length} 人）</Row></Group>}
            {canRun && (
              <Group title="台詞">
                <Row disabled={review === 0} onClick={() => onBulk("review")}>要確認の行だけ読み直す（{review} 行）</Row>
                <Row onClick={() => onBulk("rebuild")}>全員の台詞を作り直す</Row>
                <Row onClick={() => onBulk("asr")}>今の音を評価し直す（ASR）</Row>
              </Group>
            )}
            <Group title="設定">
              {canRun && <Row onClick={() => setPage("model")}>手元の LLM のモデル</Row>}
              {canRun && <AutoLinesSwitch project={project} show={show} />}
              <Row onClick={() => setPage("irodori")}>Irodori（声のモデル）の注意</Row>
              <Row onClick={() => setPage("queue")}>作業の列（いま {data?.queue.current ? 1 : 0}・待ち {data?.queue.waiting ?? 0}{queued === 0 ? "" : ""}）</Row>
              <div className="px-3"><ExpertSwitch /></div>
            </Group>
          </>
        )}
        {page === "import" && <ImportBox project={project} show={show} onDone={() => { onChanged(); setPage("menu"); }} />}
        {page === "new" && <NewPersonBox project={project} show={show} onCreated={(id) => { onChanged(); onCreated(id); }} />}
        {page === "voices" && <VoiceImport project={project} people={people} show={show} onChanged={onChanged} />}
        {page === "presets" && <PresetsBox project={project} presets={data?.presets ?? []} canRun={canRun} show={show} onChanged={onChanged} />}
        {page === "model" && <ModelSetting project={project} show={show} />}
        {page === "irodori" && <IrodoriNotes />}
        {page === "queue" && <QueuePanel data={data} />}
      </div>
    </BottomSheet>
  );
}
