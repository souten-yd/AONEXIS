import { useCastApi, type CastFix, type CastPersonView } from "../../../api/projectCast";
import { ByBadge, More, PlayButton, inputClass, secondaryButtonClass } from "./castParts";
import { useState } from "react";

export interface StepCtx {
  project: string; view: CastPersonView; busy: boolean; expert: boolean; run: (fn: () => Promise<unknown>) => void;
}

/** 声の説明文の先頭（例「43歳の男性。」）から性別と年齢を読む。読めなければ空。 */
export function captionProfile(caption: string): { gender?: string; age?: number } {
  const head = caption.split("。")[0] ?? "";
  const age = /(\d{1,3})\s*歳/.exec(head);
  const gender = /女性|女の子|少女/.test(head) ? "女" : /男性|男の子|少年/.test(head) ? "男" : undefined;
  const n = age ? Number(age[1]) : NaN;
  return { gender, age: n >= 1 && n <= 120 ? n : undefined };
}

export interface Draft { fix: CastFix; gender: string; age: string; note: string; prompt: string }

export function initialDraft(view: CastPersonView, fix?: CastFix): Draft {
  const person = view.person;
  const req = view.request;
  const fromCaption = captionProfile(person.caption ?? "");
  return {
    fix: fix ?? req?.fix ?? (person.origin === "new" ? "both" : "voice"),
    gender: req?.gender || person.gender || fromCaption.gender || "",
    age: String(req?.age || person.age || fromCaption.age || ""),
    note: req?.note ?? "", prompt: req?.image_prompt ?? "",
  };
}

/** ①聞く: 今の声の見本と台詞 3〜4 行（▶ 1 つずつ）。 */
export function VoiceHear({ project, view }: StepCtx) {
  const castApi = useCastApi();
  const sample = view.current.voice?.sample || view.preset?.sample || view.display_voice;
  const lines = (view.current.voice?.lines ?? view.preset?.lines ?? view.lines.map((l) => ({ text: l.text, file: l.audio }))).filter((l) => l.file).slice(0, 4);
  if (!sample && lines.length === 0) return <p className="text-sm text-zinc-500">まだ声がありません。「声を直す」から作ります。</p>;
  return (
    <div className="space-y-2">
      {sample && <div className="flex items-center gap-2"><PlayButton src={castApi.fileUrl(project, sample, view.current.voice?.at)} label="今の声を聞く" /><span className="text-sm">今の声（見本）</span></div>}
      {lines.map((l) => (
        <div key={l.file} className="flex items-center gap-2"><PlayButton src={castApi.fileUrl(project, l.file)} label="台詞を聞く" /><p className="min-w-0 text-sm text-zinc-700 dark:text-zinc-200">{l.text}</p></div>
      ))}
    </div>
  );
}

/** ②直す: 性別・年齢・メモ。立ち絵のときは「どう直したいか」が立ち絵向けになり、指示文（英文）を畳んで持つ。 */
export function RequestFields({ view, draft, onChange, onBlur, locked, expert }: {
  view: CastPersonView; draft: Draft; onChange: (d: Draft) => void; onBlur: () => void; locked: boolean; expert: boolean;
}) {
  const wantsImage = draft.fix === "image" || draft.fix === "both" || draft.fix === "either" || view.person.origin === "new";
  const wantsVoice = draft.fix !== "image";
  const placeholder = !wantsVoice ? "例: 髪を短く・傷を薄く・もう少し若く" : draft.fix === "both" ? "例: 声は低めに、絵はもう少し若く" : "例: もう少し低めで落ち着いた大人の感じ";
  const set = (patch: Partial<Draft>) => onChange({ ...draft, ...patch });
  return (
    <div className="space-y-3" data-testid="request-fields">
      <h3 className="text-sm font-semibold">{wantsVoice && wantsImage ? "声と立ち絵を直す" : wantsVoice ? "声を直す" : "立ち絵を直す"}</h3>
      {wantsVoice && (
        <div className="grid grid-cols-2 gap-2">
          <label className="text-xs text-zinc-500">性別
            <select className={inputClass} disabled={locked} value={draft.gender} onChange={(e) => set({ gender: e.target.value })} onBlur={onBlur}>
              <option value="">指定なし</option><option value="男">男</option><option value="女">女</option><option value="中性">中性</option>
            </select>
          </label>
          <label className="text-xs text-zinc-500">年齢
            <input className={inputClass} type="number" min={1} max={120} inputMode="numeric" disabled={locked} value={draft.age} onChange={(e) => set({ age: e.target.value })} onBlur={onBlur} />
          </label>
        </div>
      )}
      <label className="block text-xs text-zinc-500">どう直したいか
        <textarea className={inputClass} rows={3} maxLength={600} disabled={locked} value={draft.note} onChange={(e) => set({ note: e.target.value })} onBlur={onBlur} placeholder={placeholder} />
      </label>
      <p className="text-xs text-zinc-500">話し言葉で書けば、手元の LLM が{wantsVoice ? "声の説明文" : "立ち絵の指示文"}に直します。</p>
      {view.warnings.length > 0 && wantsVoice && (
        <ul className="space-y-1 rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-200" data-testid="warnings">
          {view.warnings.map((w) => <li key={w.text}>{w.text}</li>)}
        </ul>
      )}
      {wantsImage && expert && (
        <More summary="立ち絵の指示文を自分で書く（英文・空なら手元の LLM が作ります）">
          <textarea className={inputClass} rows={3} maxLength={4000} disabled={locked} value={draft.prompt} onChange={(e) => set({ prompt: e.target.value })} onBlur={onBlur} />
        </More>
      )}
    </div>
  );
}

const VIOLATION: Record<string, string> = { gender: "性別が合わない", "性別の高さ": "性別が合わない", cer: "読み間違い", too_short: "短すぎる", too_long: "長すぎる" };
/** 候補を落とす違反だけ。長いだけ（10 秒超）の「長さ」は落とさない（backend の hard_violations と同じ決まり）。 */
const LONG_OK_SEC = 10;
function isLongOnly(v: string, sec: number | null | undefined): boolean {
  return (v === "長さ" || v === "too_long") && sec != null && sec > LONG_OK_SEC;
}
function hardViolations(c: { violations: string[]; sec?: number | null }): string[] {
  return c.violations.filter((v) => !isLongOnly(v, c.sec));
}
function violationText(v: string): string {
  if (VIOLATION[v]) return VIOLATION[v];
  if (/性別|gender|f0/i.test(v)) return "性別が合わない";
  if (/誤り|cer|読み/i.test(v)) return "読み間違い";
  if (/短/.test(v) || /short/i.test(v)) return "短すぎる";
  if (/長/.test(v) || /long/i.test(v)) return "長すぎる";
  return v;
}

/** ③選ぶ: 候補の行をタップで選ぶ（◉）。▶ は聞く。落ちた候補は薄く、理由を日本語で。 */
export function VoiceCandidates({ project, view, busy, expert, run, picked, onPick, redoOpen, note, onNote }: StepCtx & {
  picked: number | null; onPick: (i: number) => void; redoOpen: boolean; note: string; onNote: (v: string) => void;
}) {
  const castApi = useCastApi();
  const voice = view.flow.voice;
  if (!voice) return null;
  return (
    <div className="space-y-3">
      <p className="text-sm text-zinc-600 dark:text-zinc-300">候補を聞いて 1 本選びます</p>
      {view.all_rejected && (
        <div className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-500/10 dark:text-amber-200" data-testid="all-rejected">
          4 本とも判定で落ちました（{[...new Set(voice.candidates.flatMap((c) => hardViolations(c).map(violationText)))].join("・") || "作れませんでした"}）。{voice.candidates.some((c) => hardViolations(c).some((v) => violationText(v) === "性別が合わない")) ? "性別と年齢を確かめて、" : ""}作り直してください。
        </div>
      )}
      <ul className="space-y-2" role="radiogroup" aria-label="声の候補">
        {voice.candidates.map((c) => {
          const hard = hardViolations(c);
          const rejected = hard.length > 0 || !c.file;
          const longOnly = c.violations.some((v) => isLongOnly(v, c.sec));
          const on = picked === c.index;
          return (
            <li key={c.index} className={`flex items-center gap-1 rounded-xl border p-1 ${on ? "border-accent-600 bg-accent-50 dark:bg-accent-500/10" : "border-zinc-200 dark:border-zinc-800"} ${rejected ? "opacity-60" : ""}`}>
              {c.file ? <PlayButton src={castApi.fileUrl(project, c.file, c.asset_id)} label={`候補 ${c.index} を聞く`} /> : <span className="h-11 w-11 shrink-0" />}
              <button type="button" role="radio" aria-checked={on} disabled={!c.file} onClick={() => onPick(c.index)}
                className="flex min-h-11 min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-0.5 px-1 text-left text-sm">
                <strong>候補 {c.index}</strong>
                {voice.recommended === c.index && !rejected && <span className="rounded bg-accent-100 px-1.5 text-[11px] text-accent-700 dark:bg-accent-500/20 dark:text-accent-200">おすすめ</span>}
                {!c.file && <span className="text-[11px] text-red-600">作れませんでした</span>}
                {[...new Set(hard.map(violationText))].map((v) => <span key={v} className="text-[11px] text-red-600 dark:text-red-300">{v}</span>)}
                {longOnly && <span className="text-[11px] text-zinc-500">長め（使えます）</span>}
                {expert && <span className="w-full text-[11px] text-zinc-500">{c.sec != null ? `${c.sec.toFixed(1)} 秒` : ""}{c.cer != null ? ` · 誤り率 ${c.cer.toFixed(2)}` : ""}{c.f0 != null ? ` · F0 ${Math.round(c.f0)}Hz` : ""} · seed {c.seed}</span>}
              </button>
              {c.file && <button type="button" disabled={busy} aria-pressed={c.star} aria-label={c.star ? "推しを外す" : "推しにする"} className="grid h-11 w-11 shrink-0 place-items-center text-lg text-zinc-500"
                onClick={() => run(() => castApi.voice.star(project, view.person.id, c.index))}>{c.star ? "★" : "☆"}</button>}
              {on && <span aria-hidden className="pr-2 text-accent-600">◉</span>}
            </li>
          );
        })}
      </ul>
      {redoOpen && <RedoNote note={note} onNote={onNote} />}
    </div>
  );
}

/** 作り直すときの注文の欄（「作り直す」を押したら開く）。 */
export function RedoNote({ note, onNote }: { note: string; onNote: (v: string) => void }) {
  return (
    <label className="block text-xs text-zinc-500">足したい注文（空でも作り直せます）
      <textarea className={inputClass} rows={2} maxLength={400} value={note} onChange={(e) => onNote(e.target.value)} placeholder="例: もう少し低めで落ち着いた感じ" />
    </label>
  );
}

/** ④試す: 試した声で台詞 4 行（▶ + 文 + 合格／不合格の印）。 */
export function VoiceTrial({ project, view, busy, expert, run, redoOpen, note, onNote }: StepCtx & { redoOpen: boolean; note: string; onNote: (v: string) => void }) {
  const castApi = useCastApi();
  const trial = view.flow.voice?.trial;
  const id = view.person.id;
  const [readings, setReadings] = useState((view.flow.voice?.readings ?? []).join(" "));
  if (!trial) return null;
  return (
    <div className="space-y-3">
      <p className="text-sm text-zinc-600 dark:text-zinc-300">候補 {trial.candidate} で試した音を聞いて、よければ採用します</p>
      <ul className="space-y-2">
        {trial.lines.map((l) => (
          <li key={l.key} className="flex items-start gap-2">
            {l.file ? <PlayButton src={castApi.fileUrl(project, l.file)} label="試した台詞を聞く" /> : <span className="h-11 w-11 shrink-0" />}
            <div className="min-w-0 flex-1 pt-1">
              <p className="text-sm">{l.text}</p>
              <p className={`text-xs ${l.status === "ok" ? "text-emerald-700 dark:text-emerald-300" : l.status === "unchecked" ? "text-zinc-500" : "text-red-600 dark:text-red-300"}`}>
                {l.status === "ok" ? "合格" : l.status === "unchecked" ? "未検査" : "不合格"}{l.reason && l.status !== "ok" ? ` · ${l.reason}` : ""}
                {expert && l.cer != null ? ` · 誤り率 ${l.cer.toFixed(2)}` : ""}{expert && l.added_ratio != null ? ` · 付け足し ${l.added_ratio.toFixed(2)}` : ""}{expert && l.spoken_sec != null ? ` · ${l.spoken_sec.toFixed(1)} 秒` : ""}
              </p>
            </div>
          </li>
        ))}
      </ul>
      {trial.excluded.length > 0 && expert && (
        <ul className="rounded-xl bg-zinc-50 p-2 text-xs text-zinc-500 dark:bg-zinc-800/50">{trial.excluded.map((e) => <li key={e.text}>外した行: {e.text} … {e.reason}</li>)}</ul>
      )}
      {redoOpen && <RedoNote note={note} onNote={onNote} />}
      <More summary="読みを直す">
        <label className="block text-xs text-zinc-500">読みの辞書の名前（空白区切り。SonicForge の readings に登録した辞書）
          <input className={inputClass} value={readings} onChange={(e) => setReadings(e.target.value)} />
        </label>
        <button type="button" className={secondaryButtonClass} disabled={busy}
          onClick={() => run(() => castApi.voice.retrial(project, id, "readings", readings.split(/\s+/).filter(Boolean)))}>この辞書で読み直す</button>
      </More>
    </div>
  );
}

/** ⑤採用。 */
export function VoiceAdopted({ view }: StepCtx) {
  return (
    <p className="rounded-xl bg-emerald-50 p-3 text-sm text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200" data-testid="adopted-note">
      ✓ 採用しました。{view.current.voice ? `${view.current.voice.voice_name} として登録します。` : ""}台詞は一覧の「台詞を作り直す」でまとめて作れます。
    </p>
  );
}

/** エキスパート: 声の説明文（直せます）。 */
export function CaptionEditor({ project, view, busy, run }: StepCtx) {
  const castApi = useCastApi();
  const voice = view.flow.voice;
  const [caption, setCaption] = useState<string | null>(null);
  if (!voice?.caption_used) return null;
  return (
    <More summary="声の説明文（直せます）">
      <p className="text-xs text-zinc-500">作った方法:<ByBadge by={voice.caption_by} /></p>
      <textarea className={inputClass} rows={3} maxLength={1000} value={caption ?? voice.caption_used} onChange={(e) => setCaption(e.target.value)} />
      <button type="button" className={secondaryButtonClass} disabled={busy || caption === null || voice.stage === "design"}
        onClick={() => run(async () => { await castApi.voice.caption(project, view.person.id, caption ?? ""); setCaption(null); })}>この文で次の作り直しをする</button>
    </More>
  );
}
