import { useState } from "react";
import { useCastApi } from "../../../api/projectCast";
import { ByBadge, More, inputClass, secondaryButtonClass } from "./castParts";
import { RedoNote, type StepCtx } from "./CastVoiceSteps";

export function Img({ project, path, v, className = "" }: { project: string; path: string; v?: string | number | null; className?: string }) {
  const castApi = useCastApi();
  return <img src={castApi.fileUrl(project, path, v)} alt="" loading="lazy" className={`rounded-xl bg-zinc-100 object-cover dark:bg-zinc-800 ${className}`} />;
}

/** ①見る: 今の立ち絵。 */
export function ImageSee({ project, view }: StepCtx) {
  const current = view.current.image?.file ?? view.person.image;
  return current ? <Img project={project} path={current} v={view.current.image?.at} className="aspect-[3/4] w-40" /> : <p className="text-sm text-zinc-500">まだ立ち絵がありません。</p>;
}

/** ③選ぶ: 今の絵と 4 案を 2 列で並べ、案をタップで選ぶ（1 段。下の主ボタンで採用する）。 */
export function ImageCandidates({ project, view, busy, run, redoOpen, note, onNote }: StepCtx & { redoOpen: boolean; note: string; onNote: (v: string) => void }) {
  const castApi = useCastApi();
  const image = view.flow.image;
  const id = view.person.id;
  if (!image) return null;
  const current = view.current.image?.file ?? view.person.image;
  const tap = (index: number) => run(async () => {
    if (image.stage === "picked" && image.chosen === index) return;
    if (image.stage === "picked") await castApi.image.other(project, id);
    return castApi.image.pick(project, id, index);
  });
  return (
    <div className="space-y-3">
      <p className="text-sm text-zinc-600 dark:text-zinc-300">案をタップして選びます</p>
      <div className="grid grid-cols-2 gap-2">
        {current && <figure className="space-y-1"><Img project={project} path={current} v={view.current.image?.at} className="aspect-[3/4] w-full" /><figcaption className="text-center text-xs text-zinc-500">今の絵</figcaption></figure>}
        {image.candidates.map((c) => (
          <button key={c.index} type="button" disabled={busy} aria-pressed={image.chosen === c.index} aria-label={`案 ${c.index}`} onClick={() => tap(c.index)}
            className={`space-y-1 rounded-xl p-1 text-center ${image.chosen === c.index ? "ring-2 ring-accent-500" : ""}`}>
            <Img project={project} path={c.file} v={c.asset_id} className="aspect-[3/4] w-full" />
            <span className="block text-xs">案 {c.index}</span>
          </button>
        ))}
      </div>
      {redoOpen && <RedoNote note={note} onNote={onNote} />}
    </div>
  );
}

export function ImagePrompt({ project, view, busy, run }: StepCtx) {
  const castApi = useCastApi();
  const image = view.flow.image;
  const [prompt, setPrompt] = useState<string | null>(null);
  if (!image?.prompt) return null;
  return (
    <More summary="立ち絵の指示文（英文・直せます）">
      <p className="text-xs text-zinc-500">作った方法:<ByBadge by={image.prompt_by} /></p>
      <textarea className={inputClass} rows={4} maxLength={4000} value={prompt ?? image.prompt} onChange={(e) => setPrompt(e.target.value)} />
      <button type="button" className={secondaryButtonClass} disabled={busy || prompt === null}
        onClick={() => run(async () => { await castApi.image.prompt(project, view.person.id, prompt ?? ""); setPrompt(null); })}>この指示文で保存</button>
    </More>
  );
}

export interface DescribeDraft { caption: string; ref_text: string }

/** 新しい人物の③説明文。編集内容は親が持つ（主ボタン「この説明文で声を作る」が保存してから確定する）。 */
export function DescribeBody({ view, draft, onDraft }: Pick<StepCtx, "view"> & { draft: DescribeDraft | null; onDraft: (d: DescribeDraft) => void }) {
  const describe = view.flow.describe;
  if (!describe) return null;
  if (describe.stage !== "ready") return <p className="text-sm text-zinc-600 dark:text-zinc-300">{describe.caption}</p>;
  const cur = draft ?? { caption: describe.caption, ref_text: describe.ref_text };
  return (
    <div className="space-y-2">
      <p className="text-xs text-zinc-500">選んだ立ち絵と設定から手元の VLM が作りました（クラウドへは送りません）。作った方法:<ByBadge by={describe.by} /></p>
      <label className="block text-xs text-zinc-500">声の説明文（日本語の自然文。先頭に歳と性別）
        <textarea className={inputClass} rows={3} maxLength={1000} value={cur.caption} onChange={(e) => onDraft({ ...cur, caption: e.target.value })} />
      </label>
      <label className="block text-xs text-zinc-500">読む文（15〜40 字。いま {cur.ref_text.length} 字）
        <input className={inputClass} maxLength={400} value={cur.ref_text} onChange={(e) => onDraft({ ...cur, ref_text: e.target.value })} />
      </label>
    </div>
  );
}
