/** 案件の各区画（概要・ヒアリング・請求項・期限・AI 支援）。Patents.tsx のシートから案件ページへ移したもの。先行文献は CasePriorArt.tsx。 */
import { lazy, Suspense, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { patentsApi, type CaseDetail, type ClaimChart, type PatentMeta } from "../../api/patents";
import { useToasts } from "../../stores";
import { IconButton, Skeleton, primaryButtonClass, secondaryButtonClass } from "../../components/ui";
import { IconTrash } from "../../components/icons";
import { useAssistantAsr, useVoiceMeter } from "../workflows/useAssistantAsr";
import { Field, STATUS_LABEL, input, inputBase, subheading } from "./shared";
import { CaseTimeline } from "./DeadlineTimeline";
import { ClaimJudge, type JudgeCandidate } from "./ClaimJudge";

const MarkdownMessage = lazy(() => import("../workflows/MarkdownMessage"));

const DATA_FIELDS: [string, string][] = [
  ["field", "技術分野"], ["problem", "課題"], ["solution", "解決手段（構成）"], ["effect", "効果"], ["embodiment", "実施例"],
];

export interface TabProps { c: CaseDetail; meta: PatentMeta; editable: boolean; onSaved: (c: CaseDetail) => void; onError: (e: unknown) => void }

export function SummaryTab({ c, meta, editable, onSaved, onError }: TabProps) {
  const show = useToasts((s) => s.show);
  const [title, setTitle] = useState(c.title);
  const [stage, setStage] = useState(c.stage);
  const [data, setData] = useState<Record<string, string | boolean>>(c.data);
  useEffect(() => { setTitle(c.title); setStage(c.stage); setData(c.data); }, [c.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = useMutation({
    mutationFn: () => patentsApi.patch(c.id, { title, stage, data }),
    onSuccess: (next) => { onSaved(next); show("保存しました"); },
    onError,
  });
  const stageInfo = meta.stages.find((s) => s.id === stage);
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Field label="発明の名称"><input className={input} value={title} disabled={!editable} onChange={(e) => setTitle(e.target.value)} /></Field>
      <Field label="段階">
        <select className={input} value={stage} disabled={!editable} onChange={(e) => setStage(e.target.value)}>
          {meta.stages.map((s, i) => <option key={s.id} value={s.id}>{i + 1}. {s.label}</option>)}
        </select>
        {stageInfo && <p className="mt-1 text-xs text-zinc-500">{stageInfo.goal}</p>}
      </Field>
      {DATA_FIELDS.map(([key, label]) => (
        <Field key={key} label={label}>
          <textarea className={`${input} min-h-20`} value={String(data[key] ?? "")} disabled={!editable}
            onChange={(e) => setData({ ...data, [key]: e.target.value })} />
        </Field>
      ))}
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={Boolean(data.foreign_resident)} disabled={!editable}
          onChange={(e) => setData({ ...data, foreign_resident: e.target.checked })} />
        在外者（拒絶理由への応答期限を 3 か月で数える）
      </label>
      {editable && <button className={`${primaryButtonClass} w-full`} disabled={save.isPending}>保存</button>}
    </form>
  );
}

export function DeadlinesTab({ c, meta, editable, onSaved, onError }: TabProps) {
  const [kind, setKind] = useState("filing");
  const [date, setDate] = useState("");
  const [note, setNote] = useState("");
  const add = useMutation({
    mutationFn: () => patentsApi.addEvent(c.id, { kind, date, note }),
    onSuccess: (next) => { onSaved(next); setDate(""); setNote(""); },
    onError,
  });
  const removeEvent = useMutation({ mutationFn: (eventId: number) => patentsApi.removeEvent(c.id, eventId), onSuccess: onSaved, onError });
  return (
    <div className="space-y-4">
      {c.deadlines.length === 0 && c.events.length === 0 ? (
        <p className="text-sm text-zinc-500">出願日などの出来事を記録すると、期限の目安を出します。</p>
      ) : (
        <CaseTimeline events={c.events} deadlines={c.deadlines}
          eventLabel={(e) => `${meta.event_kinds[e.kind] ?? e.kind}${e.note ? ` — ${e.note}` : ""}`}
          eventAction={editable ? (e) => <IconButton label="削除" onClick={() => removeEvent.mutate(e.id)}><IconTrash /></IconButton> : undefined} />
      )}
      {c.deadlines.length > 0 && <p className="text-xs text-zinc-500">期限は目安です。正式な期限は特許庁の通知・弁理士に確認してください。</p>}
      {editable && (
        <section>
          <h3 className={`${subheading} mb-2`}>出来事を記録する</h3>
          <form className="grid gap-2 sm:grid-cols-[1fr_9rem]" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
            <select className={input} aria-label="出来事の種類" value={kind} onChange={(e) => setKind(e.target.value)}>
              {Object.entries(meta.event_kinds).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
            <input className={input} type="date" aria-label="日付" value={date} onChange={(e) => setDate(e.target.value)} required />
            <input className={`${input} sm:col-span-2`} placeholder="メモ（任意）" aria-label="メモ（任意）" value={note} onChange={(e) => setNote(e.target.value)} />
            <button className={`${secondaryButtonClass} sm:col-span-2`} disabled={!date || add.isPending}>出来事を記録</button>
          </form>
        </section>
      )}
    </div>
  );
}

export function ClaimsTab({ c, meta, editable, onSaved, onError }: TabProps) {
  const show = useToasts((s) => s.show);
  const latest = c.claims[0]?.text ?? String(c.data.claims_draft ?? "");
  const [text, setText] = useState(latest);
  const [chart, setChart] = useState<ClaimChart | null>(null);
  const [claimNo, setClaimNo] = useState(1);
  useEffect(() => setText(latest), [c.claims[0]?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = useMutation({
    mutationFn: () => patentsApi.saveClaims(c.id, text),
    onSuccess: (next) => { onSaved(next); show(`第 ${next.claims[0]?.version ?? 1} 版として保存しました`); },
    onError,
  });
  const runChart = useMutation({ mutationFn: () => patentsApi.claimChart(c.id, claimNo), onSuccess: setChart, onError });
  return (
    <div className="space-y-4">
      <section>
        <textarea className={`${input} min-h-48 font-mono sm:text-xs`} value={text} disabled={!editable} onChange={(e) => setText(e.target.value)}
          placeholder={"【請求項１】\n…を備え、…ことを特徴とする…。"} />
        <div className="mt-2 flex items-center gap-2">
          <span className="num flex-1 text-xs text-zinc-500">{c.claims.length ? `第 ${c.claims[0].version} 版（全 ${c.claims.length} 版）` : "未保存"}</span>
          {editable && <button className={secondaryButtonClass} disabled={!text.trim() || save.isPending} onClick={() => save.mutate()}>新しい版で保存</button>}
        </div>
      </section>
      {c.claim_elements.length > 0 && (
        <section>
          <h3 className={`${subheading} mb-2`}>構成要件（最新版）</h3>
          <div className="space-y-3">
            {c.claim_elements.map((claim) => (
              <div key={claim.no} className="rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50">
                <p className="mb-1 text-xs font-semibold">請求項 {claim.no}</p>
                <ul className="space-y-1 text-sm">
                  {claim.elements.map((el, i) => (
                    <li key={i} className="flex gap-2"><span className="w-8 shrink-0 text-xs font-semibold text-accent-600">{el.label}</span><span className="min-w-0">{el.text}</span></li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
          <div className="mt-3 flex items-center gap-2">
            <select className={`${inputBase} w-28 shrink-0`} value={claimNo} onChange={(e) => setClaimNo(Number(e.target.value))}>
              {c.claim_elements.map((cl) => <option key={cl.no} value={cl.no}>請求項 {cl.no}</option>)}
            </select>
            <button className={`${secondaryButtonClass} flex-1`} disabled={runChart.isPending} onClick={() => runChart.mutate()}>
              {runChart.isPending ? "探しています…" : "クレームチャートを作る"}
            </button>
          </div>
        </section>
      )}
      {c.claim_elements.length > 0 && (
        <ClaimJudge c={c} claimNo={claimNo} editable={editable} localAi={meta.local_ai_available} onError={onError}
          candidates={judgeCandidates(c, chart)} />
      )}
      {chart && (
        <section className="space-y-2">
          <p className="text-xs text-zinc-500">構成要件ごとにナレッジ（一般・特許・規格）を探した候補です。開示しているかは原文で確かめてください。</p>
          {chart.rows.map((row) => (
            <div key={row.element.label} className="rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-800">
              <p className="font-semibold"><span className="mr-2 text-accent-600">{row.element.label}</span>{row.element.text}</p>
              {row.evidence.length === 0 ? <p className="mt-1 text-xs text-zinc-500">候補なし</p> : (
                <ul className="mt-2 space-y-2">
                  {row.evidence.map((ev) => (
                    <li key={ev.doc_ref + ev.snippet.slice(0, 20)} className="text-xs">
                      <span className="font-medium">{ev.title || "（題名なし）"}</span>
                      <p className="mt-0.5 line-clamp-3 text-zinc-600 dark:text-zinc-400">{ev.snippet}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </section>
      )}
    </div>
  );
}

/** 判定の候補: 登録した先行文献（ナレッジにあるもの）→ クレームチャートの候補の順。重複なし。 */
function judgeCandidates(c: CaseDetail, chart: ClaimChart | null): JudgeCandidate[] {
  const out = new Map<string, string>();
  for (const r of c.refs) if (r.doc_ref) out.set(r.doc_ref, `[${r.category}] ${r.ref || r.doc_ref}`);
  for (const row of chart?.rows ?? []) for (const ev of row.evidence) if (!out.has(ev.doc_ref)) out.set(ev.doc_ref, ev.title || ev.doc_ref);
  return [...out].map(([doc_ref, title]) => ({ doc_ref, title }));
}

/** 発明を話して記録する。区切りごとに文字にして記録へ足し（途中で閉じても残る）、ローカル AI が本質・構成要件・請求項案に整理する。 */
export function HearingTab({ c, meta, editable, onSaved, onError, onOpenAssist }: TabProps & { onOpenAssist: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [draft, setDraft] = useState(String(c.data.hearing ?? ""));
  const [editing, setEditing] = useState(false);
  useEffect(() => { if (!editing) setDraft(String(c.data.hearing ?? "")); }, [c.data.hearing, editing]);
  const append = useMutation({ mutationFn: (text: string) => patentsApi.appendHearing(c.id, text), onSuccess: onSaved, onError });
  const replace = useMutation({
    mutationFn: () => patentsApi.appendHearing(c.id, draft, true),
    onSuccess: (next) => { onSaved(next); setEditing(false); show("保存しました"); }, onError,
  });
  const asr = useAssistantAsr({ onText: (text) => append.mutate(text), onError: (m) => show(m, "error") });
  const analyze = useMutation({
    mutationFn: () => patentsApi.assist(c.id, "hearing", ""),
    onSuccess: () => { show("ローカルの AI が整理しています（「AI 支援」に出ます）"); qc.invalidateQueries({ queryKey: ["patent", c.id] }); onOpenAssist(); },
    onError,
  });
  const latest = c.assists.find((a) => a.task === "hearing");
  const chars = String(c.data.hearing ?? "").length;
  return (
    <div className="space-y-3">
      <p className="text-sm text-zinc-600 dark:text-zinc-300">発明について自由に話してください（何を困っていたか、どう解決したか、なぜ効くか、例や数値）。
        話の切れ目ごとに文字にして記録に足します。長く話しても大丈夫です。</p>
      {editable && (
        <div className="flex flex-wrap items-center gap-2">
          {asr.active ? (
            <>
              <button className={primaryButtonClass} onClick={() => asr.finish()}>話し終える</button>
              <button className={secondaryButtonClass} onClick={() => asr.cancel()}>やめる</button>
              <Elapsed meter={asr.meter} />
            </>
          ) : (
            <button className={primaryButtonClass} onClick={() => void asr.start()} disabled={asr.phase === "installing"}>
              {asr.phase === "installing" ? "音声入力を準備しています…" : "話して記録する"}
            </button>
          )}
          {asr.pending > 0 && <span className="text-xs text-zinc-500">文字にしています…</span>}
        </div>
      )}
      <textarea className={`${input} min-h-48`} value={draft} readOnly={!editable}
        onChange={(e) => { setDraft(e.target.value); setEditing(true); }}
        placeholder="話した内容がここに入ります。手で書き足したり直したりもできます。" />
      <div className="flex flex-wrap items-center gap-2">
        <span className="num flex-1 text-xs text-zinc-500">{chars.toLocaleString()} 文字</span>
        {editable && editing && <button className={secondaryButtonClass} onClick={() => replace.mutate()} disabled={replace.isPending}>直した内容を保存</button>}
        {editable && (
          <button className={secondaryButtonClass} disabled={!meta.local_ai_available || chars < 20 || editing || analyze.isPending}
            onClick={() => analyze.mutate()}>AI で本質と請求項に整理</button>
        )}
      </div>
      {!meta.local_ai_available && <p className="text-xs text-zinc-500">整理はローカル専用のモデルで行います（いまは使えません）。記録はできます。</p>}
      {latest && <p className="text-xs text-zinc-500">前回の整理: {STATUS_LABEL[latest.status] ?? latest.status}（「AI 支援」で見られます）</p>}
    </div>
  );
}

function Elapsed({ meter }: { meter: Parameters<typeof useVoiceMeter>[0] }) {
  const { elapsedMs, levels } = useVoiceMeter(meter);
  const level = Math.min(1, (levels[levels.length - 1] ?? 0) * 8);
  const s = Math.floor(elapsedMs / 1000);
  return (
    <span className="flex items-center gap-2 text-xs text-zinc-500" aria-live="polite">
      <span className="h-2 w-16 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-700"><span className="block h-full bg-accent-600 transition-[width]" style={{ width: `${level * 100}%` }} /></span>
      <span className="num">{Math.floor(s / 60)}:{String(s % 60).padStart(2, "0")}</span>
    </span>
  );
}

export function AssistTab({ c, meta, editable, onSaved, onError }: TabProps) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const suggested = c.stage_info?.ai ?? [];
  const [task, setTask] = useState(suggested[0] ?? "interview");
  const [extra, setExtra] = useState("");
  const run = useMutation({
    mutationFn: () => patentsApi.assist(c.id, task, extra),
    onSuccess: () => { show("ローカルのモデルで作成を始めました"); qc.invalidateQueries({ queryKey: ["patent", c.id] }); },
    onError,
  });
  const review = useMutation({
    mutationFn: ({ assistId, status }: { assistId: number; status: string }) => patentsApi.review(c.id, assistId, status),
    onSuccess: onSaved, onError,
  });
  const removeAssist = useMutation({ mutationFn: (assistId: number) => patentsApi.removeAssist(c.id, assistId), onSuccess: onSaved, onError });
  const tasks = Object.entries(meta.tasks).sort(([a], [b]) => Number(!suggested.includes(a)) - Number(!suggested.includes(b)));
  return (
    <div className="space-y-4">
      {!meta.local_ai_available && (
        <p className="rounded-xl bg-zinc-100 px-3 py-2 text-xs text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
          ローカル専用のモデルが使えないため実行できません。案件の内容はクラウドへ送りません。
        </p>
      )}
      {editable && (
        <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); run.mutate(); }}>
          <select className={input} value={task} onChange={(e) => setTask(e.target.value)}>
            {tasks.map(([k, label]) => <option key={k} value={k}>{suggested.includes(k) ? `★ ${label}` : label}</option>)}
          </select>
          <textarea className={`${input} min-h-16`} placeholder="追加の指示（拒絶理由通知の本文など、任意）" value={extra} onChange={(e) => setExtra(e.target.value)} />
          <button className={`${primaryButtonClass} w-full`} disabled={!meta.local_ai_available || run.isPending}>ローカル AI で作成</button>
          <p className="text-xs text-zinc-500">★ は今の段階で使う支援。結果はモデルの推論で、原文と照合するまで未確認として扱います。</p>
        </form>
      )}
      <ul className="space-y-3">
        {c.assists.map((a) => (
          <li key={a.id} className="rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-sm font-semibold">{a.label}</span>
              <span className="shrink-0 text-xs text-zinc-500">{STATUS_LABEL[a.status] ?? a.status}</span>
              {editable && <IconButton label="記録を削除" onClick={() => removeAssist.mutate(a.id)}><IconTrash /></IconButton>}
            </div>
            {a.status === "succeeded" && (
              <>
                <p className="mt-1 text-xs text-zinc-500">
                  モデルの推論 · {a.review_status === "checked" ? "確認済み" : a.review_status === "rejected" ? "不採用" : "未確認"}
                </p>
                <div className="prose prose-sm mt-2 max-w-none dark:prose-invert">
                  <Suspense fallback={<Skeleton className="h-16" />}><MarkdownMessage text={a.answer} /></Suspense>
                </div>
                {a.evidence.length > 0 && (
                  <details className="mt-2 text-xs text-zinc-500">
                    <summary className="cursor-pointer">根拠にした文書（{a.evidence.length}）</summary>
                    <ol className="mt-1 list-decimal space-y-0.5 pl-5">
                      {a.evidence.map((e, i) => <li key={i}>{e.title || "（題名なし）"}</li>)}
                    </ol>
                  </details>
                )}
                {editable && (
                  <div className="mt-2 flex gap-2">
                    <button className={secondaryButtonClass} onClick={() => review.mutate({ assistId: a.id, status: "checked" })}>確認済みにする</button>
                    <button className={secondaryButtonClass} onClick={() => review.mutate({ assistId: a.id, status: "rejected" })}>不採用</button>
                  </div>
                )}
              </>
            )}
            {a.status === "failed" && <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-400">{a.error}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
}
