/** 端末（PC・iPhone）のファイルを選んで送り、取り込みを始める共通の入口（Knowledge の本・PDF・規格・テキスト）。
 *  手本はアシスタントの添付（uploadWithProgress で進み具合を出す）。ここは「選ぶ・落とす → 送る → 取り込みの Job を始める」を
 *  1 件ずつ続けて行い、行ごとに状態（待機・送信 NN%・取り込み中・完了・失敗の理由）を見せる。
 *  取り込みそのものは start() が呼ぶ既存の API（Job はサーバー側で続く）。サーバーのパスで入れる欄は呼ぶ側がエキスパートに置く。 */
import { useRef, useState } from "react";
import { knowledgeApi, type UploadedFile } from "../../api/knowledge";
import { JobProgress } from "./JobProgress";

type Row = { id: number; name: string; size: number; phase: "wait" | "upload" | "job" | "done" | "error"; ratio: number; jobId?: string; error?: string };

const mb = (n: number) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

export function UploadQueue({ accept, hint, start, onFinished, disabled = false, multiple = true, plain = false }: {
  accept: string;                                      // input の accept（拡張子で書く。image/* にしないので iPhone の「ファイル」から選べる）
  hint: string;                                        // 受けられる種類の説明
  start: (up: UploadedFile, file: File) => Promise<{ job_id: string }>;
  onFinished?: (summary: { ok: number; failed: number }) => void;
  disabled?: boolean;
  multiple?: boolean;
  /** 枠の中に置くとき: 破線の枠を描かず、ボタンを控えめにする（「入れる」の口） */
  plain?: boolean;
}) {
  const [rows, setRows] = useState<Row[]>([]);
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const seq = useRef(0);
  const outcome = useRef({ ok: 0, failed: 0, pending: 0 });
  const chain = useRef<Promise<void>>(Promise.resolve());
  const patch = (id: number, p: Partial<Row>) => setRows((r) => r.map((x) => (x.id === id ? { ...x, ...p } : x)));
  const settle = (ok: boolean) => {
    const o = outcome.current;
    if (ok) o.ok += 1; else o.failed += 1;
    o.pending -= 1;
    if (o.pending === 0) { onFinished?.({ ok: o.ok, failed: o.failed }); outcome.current = { ok: 0, failed: 0, pending: 0 }; }
  };
  const exts = accept.split(",").map((a) => a.trim().toUpperCase().replace(/^\./, "")).filter(Boolean).join("・");
  const allowed = (name: string) => accept.split(",").map((a) => a.trim().toLowerCase()).filter((a) => a.startsWith(".")).some((a) => name.toLowerCase().endsWith(a));
  const add = (list: FileList | File[] | null) => {
    const files = Array.from(list ?? []).slice(0, 20);
    if (disabled || files.length === 0) return;
    for (const file of files) {
      const id = ++seq.current;
      const bad = !allowed(file.name);
      setRows((r) => [...r, { id, name: file.name, size: file.size, phase: bad ? "error" : "wait", ratio: 0, error: bad ? `この種類は使えません（使えるのは ${exts} だけです）` : undefined }]);
      if (bad) continue;
      outcome.current.pending += 1;
      // 1 件ずつ続けて送る（回線とサーバーの書き込みを取り合わない）。取り込みの Job は送り終わりの順にサーバー側で回る
      chain.current = chain.current.then(async () => {
        try {
          patch(id, { phase: "upload", ratio: 0 });
          const up = await knowledgeApi.upload(file, (ratio) => patch(id, { ratio }));
          const { job_id } = await start(up, file);
          patch(id, { phase: "job", jobId: job_id, ratio: 1 });
        } catch (e) {
          patch(id, { phase: "error", error: e instanceof Error ? e.message : String(e) });
          settle(false);
        }
      });
    }
  };
  return (
    <div className="space-y-2">
      <div
        onDragOver={(e) => { if (disabled) return; e.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); add(e.dataTransfer.files); }}
        className={plain ? `flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl transition-colors ${over ? "bg-accent-50 outline-dashed outline-2 outline-accent-500 dark:bg-accent-950/30" : ""}`
          : `rounded-xl border-2 border-dashed p-4 text-center transition-colors ${over ? "border-accent-500 bg-accent-50 dark:bg-accent-950/30" : "border-zinc-300 dark:border-zinc-700"}`}
      >
        <button type="button" disabled={disabled} onClick={() => input.current?.click()}
          className={plain ? "inline-flex min-h-11 shrink-0 items-center rounded-xl border border-zinc-300 px-4 text-sm font-medium hover:border-zinc-400 disabled:opacity-40 dark:border-zinc-700"
            : "w-full rounded-xl bg-accent-600 px-4 py-3 text-sm font-medium text-white hover:bg-accent-700 disabled:opacity-40 sm:w-auto"}>
          ファイルを選ぶ
        </button>
        <p className={`${plain ? "min-w-0 flex-1 basis-40" : "mt-2"} text-xs leading-relaxed text-zinc-500`}>{hint}<span className="hidden sm:inline">。ここへドラッグ＆ドロップもできます</span></p>
        <input ref={input} type="file" accept={accept} multiple={multiple} hidden aria-label="端末のファイル"
          onChange={(e) => { add(e.target.files); e.target.value = ""; }} />
      </div>
      {rows.length > 0 && (
        <ul className="space-y-2" aria-label="送信の状況">
          {rows.map((r) => (
            <li key={r.id} className="rounded-xl border border-zinc-200 p-2.5 text-xs dark:border-zinc-700">
              <div className="flex items-baseline justify-between gap-2">
                <span className="min-w-0 truncate font-medium text-zinc-700 dark:text-zinc-200">{r.name}</span>
                <span className="num shrink-0 text-zinc-400">{mb(r.size)}</span>
              </div>
              {r.phase === "wait" && <p className="mt-1 text-zinc-500">順番待ち</p>}
              {r.phase === "upload" && (
                <>
                  <p className="mt-1 text-zinc-500">送信中 {Math.round(r.ratio * 100)}%</p>
                  <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-700"><div className="h-full rounded-full bg-accent-500 transition-all" style={{ width: `${Math.round(r.ratio * 100)}%` }} /></div>
                </>
              )}
              {r.phase === "job" && r.jobId && (
                <div className="mt-1.5">
                  <JobProgress jobId={r.jobId} onFinished={(job) => {
                    const ok = job.status === "succeeded";
                    patch(r.id, ok ? { phase: "done" } : { phase: "error", error: job.error || "取り込みに失敗しました" });
                    settle(ok);
                  }} />
                </div>
              )}
              {r.phase === "done" && <p className="mt-1 text-emerald-700 dark:text-emerald-300">取り込みました</p>}
              {r.phase === "error" && <p role="alert" className="mt-1 break-words text-red-600 dark:text-red-400">{r.error}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
