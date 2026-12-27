import { Fragment, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCastApi, type CastFix, type CastPersonView, type CastSummary } from "../../../api/projectCast";
import { useExpert } from "../../../components/ExpertSwitch";
import { useToasts } from "../../../stores";
import { LinesBody } from "./CastLines";
import {
  CaptionEditor, RequestFields, VoiceAdopted, VoiceCandidates, VoiceHear, VoiceTrial, initialDraft, type Draft, type StepCtx,
} from "./CastVoiceSteps";
import { DescribeBody, ImageCandidates, ImagePrompt, ImageSee, Img, type DescribeDraft } from "./CastImageSteps";
import { ActionBar, AddonNotice, More, PlayButton, Pill, Stepper, bigPrimaryClass, textButtonClass } from "./castParts";
import { cardState, defaultTrack, hasBothTracks, personStep, type StepOptions } from "./castState";

/** 人物 1 人を開く（一覧とは別に、この人の詳しい状態だけを取りに行く）。 */
export function usePerson(project: string, id: string | undefined) {
  const castApi = useCastApi();
  return useQuery({
    queryKey: ["project-cast", project, "person", id],
    queryFn: () => castApi.person(project, id as string),
    enabled: !!id,
    refetchInterval: (query) => {
      const s = query.state.data?.status;
      return s === "working" || s === "submitted" ? 2000 : 10_000;
    },
  });
}

function ProfileSection({ person }: { person: CastPersonView["person"] }) {
  const rows: [string, string][] = ([
    ["年齢・性別", [person.age ? `${person.age}歳` : "", person.gender ?? ""].filter(Boolean).join("・")],
    ["見た目", person.look], ["性格", person.personality], ["話し方", person.speech_style], ["設定", person.profile],
    ["声の説明文", person.caption], ["見本の文", person.ref_text],
  ] as [string, string | undefined][]).filter((r): r is [string, string] => Boolean(r[1]?.trim()));
  if (rows.length === 0) return <p className="text-xs text-zinc-500">設定はまだありません。</p>;
  return (
    <dl className="grid grid-cols-[5.5rem_1fr] gap-x-2 gap-y-1 text-xs">
      {rows.map(([k, v]) => (<Fragment key={k}><dt className="text-zinc-500">{k}</dt><dd className="whitespace-pre-wrap text-zinc-700 dark:text-zinc-200">{v}</dd></Fragment>))}
    </dl>
  );
}

function Fold({ title, open, children, testid }: { title: string; open?: boolean; children: React.ReactNode; testid?: string }) {
  return (
    <details open={open} className="rounded-xl border border-zinc-200 px-3 py-1 dark:border-zinc-800" data-testid={testid}>
      <summary className="flex min-h-11 cursor-pointer select-none items-center text-sm font-medium">{title}</summary>
      <div className="space-y-2 pb-3">{children}</div>
    </details>
  );
}

const fmt = (at?: string) => at?.slice(0, 16).replace("T", " ") ?? "";

export function PersonDetail({ project, view: listView, summary, index, total, prevId, nextId, onOpen, onList }: {
  project: string; view: CastPersonView; summary: CastSummary | undefined; index: number; total: number;
  prevId?: string; nextId?: string; onOpen: (id: string) => void; onList: () => void;
}) {
  const castApi = useCastApi();
  const show = useToasts((s) => s.show);
  const queryClient = useQueryClient();
  const expert = useExpert();
  const live = usePerson(project, listView.person.id).data;
  const view = live ?? listView;
  const person = view.person;
  const id = person.id;
  const [track, setTrack] = useState<"voice" | "image">(() => defaultTrack(listView));
  const [justAdopted, setJustAdopted] = useState(false);
  const [picked, setPicked] = useState<number | null>(null);
  const [redoOpen, setRedoOpen] = useState(false);
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState<Draft>(() => initialDraft(listView));
  const [describeDraft, setDescribeDraft] = useState<DescribeDraft | null>(null);
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const dirty = useRef(false);
  const isDraft = view.status === "draft" && !view.request?.locked;
  const isDraftRef = useRef(isDraft);
  isDraftRef.current = isDraft;

  const act = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ["project-cast", project] }); },
    onError: (error) => show(error instanceof Error ? error.message : "操作できません", "error"),
  });
  const run = (fn: () => Promise<unknown>) => act.mutate(fn);
  const busy = act.isPending;

  const body = (d: Draft) => ({ fix: d.fix, gender: d.gender, age: d.age ? Number(d.age) : null, note: d.note, image_prompt: d.fix === "voice" ? "" : d.prompt });
  const saveDraft = () => { dirty.current = false; return castApi.saveRequest(project, id, body(draftRef.current)); };
  // 欄を離れたとき・画面を離れたときに、下書きを自動で保存する
  useEffect(() => () => {
    if (dirty.current && isDraftRef.current) void castApi.saveRequest(project, id, body(draftRef.current)).catch(() => undefined);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project, id]);
  const changeDraft = (d: Draft) => { dirty.current = true; setDraft(d); };

  const opts: StepOptions = { track, justAdopted, picked, hasNext: !!nextId };
  const step = personStep(view, opts);
  const both = hasBothTracks(view);
  const voice = view.flow.voice;
  const image = view.flow.image;
  const reviewSide = { voice: !!voice && !voice.job && !voice.error && (voice.stage === "select" || (voice.stage === "trial" && !!voice.trial)),
    image: !!image && !image.job && !image.error && (image.stage === "select" || image.stage === "picked") };

  const startFix = (fix: CastFix) => run(async () => {
    const d = { ...initialDraft(view, fix), note: "", prompt: "" };
    setDraft(d); dirty.current = false;
    setTrack(fix === "image" ? "image" : "voice");
    await castApi.saveRequest(project, id, body(d));
  });
  const failedTarget = (): "voice" | "image" | "describe" => (view.flow.describe?.error ? "describe" : image?.error ? "image" : "voice");
  const submitDraft = () => run(async () => { await saveDraft(); return castApi.submit(project, id); });

  const doAction = (action: string) => {
    switch (action) {
      case "fix_voice": return startFix("voice");
      case "fix_image": return startFix("image");
      case "fix_both": return startFix("both");
      case "match": return run(async () => { await castApi.saveRequest(project, id, { fix: "match", gender: draft.gender, age: draft.age ? Number(draft.age) : null, note: "", image_prompt: "" }); return castApi.submit(project, id); });
      case "submit": return submitDraft();
      case "discard": case "cancel": return run(async () => { dirty.current = false; setRedoOpen(false); setPicked(null); return castApi.cancel(project, id); });
      case "retry": return run(() => castApi.retry(project, id, failedTarget()));
      case "pick": return run(async () => { if (picked) return castApi.voice.pick(project, id, picked); });
      case "redo_open": return setRedoOpen(true);
      case "redo": return run(async () => { const n = note; setNote(""); setRedoOpen(false); setPicked(null);
        return step.track === "image" || (step.track === "new" && step.now === "1") ? castApi.image.redo(project, id, n) : castApi.voice.redo(project, id, n); });
      case "adopt": return run(async () => { const r = await castApi.voice.adopt(project, id); setJustAdopted(true); return r; });
      case "other": return run(() => castApi.voice.other(project, id));
      case "retrial": return run(() => castApi.voice.retrial(project, id, "punctuation"));
      case "image_adopt": return run(() => castApi.image.adopt(project, id));
      case "describe_confirm": return run(async () => { if (describeDraft) await castApi.describe.save(project, id, describeDraft.caption, describeDraft.ref_text); setDescribeDraft(null); return castApi.describe.confirm(project, id); });
      case "describe_redo": return run(() => castApi.describe.redo(project, id));
      case "lines_one": return run(() => castApi.linesRebuild(project, id));
      case "next": return nextId ? onOpen(nextId) : onList();
      default: return undefined;
    }
  };

  let primary = step.primary;
  if (redoOpen && primary && (primary.action === "redo_open" || primary.action === "pick" || primary.action === "adopt" || primary.action === "image_adopt")) {
    primary = { label: step.track === "image" || (step.track === "new" && step.now === "1") ? "この注文で 4 案作り直す" : "この注文で 4 本作り直す", action: "redo" };
  }
  const secondary = step.secondary.filter((s) => !(redoOpen && s.action === "redo_open"));
  const ctx: StepCtx = { project, view, busy, expert, run };
  const sonicOff = (step.needs === "sonic" || step.needs === "both") && summary && !summary.addons.sonic.ok ? summary.addons.sonic : null;
  const mediaOff = (step.needs === "media" || step.needs === "both") && summary && !summary.addons.media.ok ? summary.addons.media : null;
  const blocked = Boolean(sonicOff || mediaOff);
  const st = cardState(view);
  const nowSample = view.current.voice?.sample || view.preset?.sample || view.display_voice;

  let content: React.ReactNode = null;
  if (!step.error) {
    const n = Number(step.now);
    if (step.track === "voice") {
      content = n === 0 ? <VoiceHear {...ctx} />
        : n === 1 ? <RequestFields view={view} draft={draft} onChange={changeDraft} onBlur={() => { if (dirty.current && isDraft) void saveDraft(); }} locked={!isDraft} expert={expert} />
        : n === 2 ? (voice?.candidates.length ? <VoiceCandidates {...ctx} picked={picked ?? voice.chosen} onPick={setPicked} redoOpen={redoOpen} note={note} onNote={setNote} /> : null)
        : n === 3 ? <VoiceTrial {...ctx} redoOpen={redoOpen} note={note} onNote={setNote} /> : <VoiceAdopted {...ctx} />;
    } else if (step.track === "image") {
      content = n === 0 ? <ImageSee {...ctx} />
        : n === 1 ? <RequestFields view={view} draft={draft} onChange={changeDraft} onBlur={() => { if (dirty.current && isDraft) void saveDraft(); }} locked={!isDraft} expert={expert} />
        : n === 2 ? (image?.candidates.length ? <ImageCandidates {...ctx} redoOpen={redoOpen} note={note} onNote={setNote} /> : null) : <ImageSee {...ctx} />;
    } else {
      content = n === 0 ? <RequestFields view={view} draft={draft} onChange={changeDraft} onBlur={() => { if (dirty.current && isDraft) void saveDraft(); }} locked={!isDraft} expert={expert} />
        : n === 1 ? (image?.candidates.length ? <ImageCandidates {...ctx} redoOpen={redoOpen} note={note} onNote={setNote} /> : null)
        : n === 2 ? <DescribeBody view={view} draft={describeDraft} onDraft={setDescribeDraft} />
        : n === 3 ? (voice?.candidates.length ? <VoiceCandidates {...ctx} picked={picked ?? voice.chosen} onPick={setPicked} redoOpen={redoOpen} note={note} onNote={setNote} /> : null)
        : n === 4 ? <VoiceTrial {...ctx} redoOpen={redoOpen} note={note} onNote={setNote} /> : <VoiceAdopted {...ctx} />;
    }
  }

  return (
    <div className="space-y-3 pb-2" data-testid="person-detail">
      <div className="flex items-start gap-3">
        {view.display_image && <Img project={project} path={view.display_image} v={view.current.image?.at} className="h-[72px] w-[72px] shrink-0" />}
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-lg font-semibold">{person.name}</h2>
          <p className="truncate text-xs text-zinc-500">{[person.group, person.role].filter(Boolean).join(" · ") || person.id}</p>
          <div className="mt-1 flex flex-wrap items-center gap-1.5"><Pill tone={st.tone}>{st.label}</Pill>{st.next && <span className="text-[11px] text-zinc-500">{st.next}</span>}</div>
        </div>
        <div className="flex shrink-0 flex-col items-end">
          {nowSample && <PlayButton src={castApi.fileUrl(project, nowSample, view.current.voice?.at)} label="今の声を聞く" />}
          <div className="flex items-center text-xs text-zinc-500" aria-label="前の人・次の人">
            <button type="button" className="grid h-11 w-9 place-items-center" aria-label="前の人" disabled={!prevId || total < 2} onClick={() => prevId && onOpen(prevId)}>‹</button>
            <span className="tabular-nums">{index + 1}/{total}</span>
            <button type="button" className="grid h-11 w-9 place-items-center" aria-label="次の人" disabled={!nextId} onClick={() => nextId && onOpen(nextId)}>›</button>
          </div>
        </div>
      </div>

      {both && (
        <div className="flex gap-1 rounded-xl bg-zinc-100 p-1 dark:bg-zinc-800" role="tablist" aria-label="直す対象">
          {(["voice", "image"] as const).map((t) => (
            <button key={t} type="button" role="tab" aria-selected={track === t} onClick={() => { setTrack(t); setPicked(null); setRedoOpen(false); }}
              className={`inline-flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-lg text-sm ${track === t ? "bg-white font-semibold shadow-sm dark:bg-zinc-900" : "text-zinc-600 dark:text-zinc-300"}`}>
              {t === "voice" ? "声" : "立ち絵"}{reviewSide[t] && <span aria-hidden className="h-2 w-2 rounded-full bg-orange-500 shadow-[0_0_6px_rgba(251,146,60,0.9)]" />}
            </button>
          ))}
        </div>
      )}

      <Stepper steps={step.steps} />

      {step.busy && (
        <p className="rounded-xl bg-indigo-50 px-3 py-2 text-sm text-indigo-700 dark:bg-indigo-500/10 dark:text-indigo-300" role="status" data-testid="busy">
          {step.busy.label}{step.busy.queued && (summary || live?.queue) ? `（前に ${live?.queue?.waiting ?? 0} 件）` : ""}。待つ間に次の人へ行けます。
        </p>
      )}
      {step.error && <div className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950/30 dark:text-red-300" role="alert" data-testid="step-error">{step.error}</div>}
      {content}

      <div className="space-y-2 pt-1">
        {expert && track === "voice" && <CaptionEditor {...ctx} />}
        {expert && track === "image" && <ImagePrompt {...ctx} />}
        <Fold title="キャラの設定"><ProfileSection person={person} /></Fold>
        {(view.preset || view.display_voice) && (
          <Fold title="今の声・前の版">
            {view.preset && <p className="text-xs text-zinc-500">{view.preset.version === 0 ? "取り込んだ声（版 0）" : `版 ${view.preset.version}`}（{fmt(view.preset.at)}）</p>}
            {view.preset?.previous.map((old) => (
              <div key={old.version} className="flex items-center gap-2" data-testid="preset-previous">
                {old.sample && <PlayButton src={castApi.fileUrl(project, old.sample)} label="前の版を聞く" />}
                <span className="text-xs">{old.version === 0 ? "取り込んだ声（版 0）" : `版 ${old.version}`} · {fmt(old.at)}</span>
              </div>
            ))}
          </Fold>
        )}
        {(view.lines_summary || view.lines_stale || view.preset) && (
          <Fold title={`台詞${view.lines_summary && view.lines_summary.total > 0 ? `（${view.lines_summary.ok}/${view.lines_summary.total - view.lines_summary.skipped}${view.lines_summary.review ? ` ・ 要確認 ${view.lines_summary.review}` : ""}）` : ""}`}
            open={(view.lines_summary?.review ?? 0) > 0 || undefined} testid="lines-fold">
            <LinesBody project={project} view={view} busy={busy} run={run} />
          </Fold>
        )}
        {expert && (
          <More summary="記録">
            <ul className="space-y-1 text-xs text-zinc-500">
              {view.history.slice().reverse().map((h, i) => (<li key={`${h.at}-${i}`}>{fmt(h.at)} {h.kind}{h.target ? `（${String(h.target)}）` : ""}{h.message ? ` ${String(h.message)}` : ""}</li>))}
            </ul>
          </More>
        )}
      </div>

      {/* 画面の下に貼り付く主ボタン 1 つ。担い手が使えないときは、押せるボタンの代わりに案内を出す */}
      <ActionBar>
        {blocked ? (
          <div className="space-y-2">
            {sonicOff && <AddonNotice addon="sonic" state={sonicOff.state} />}
            {mediaOff && <AddonNotice addon="media" state={mediaOff.state} />}
          </div>
        ) : (
          <div className="space-y-1">
            {primary && (
              <button type="button" data-testid="primary-action" className={bigPrimaryClass} disabled={busy || primary.disabled} onClick={() => doAction(primary.action)}>{primary.label}</button>
            )}
            {secondary.length > 0 && (
              <div className="flex flex-wrap justify-center gap-x-1" data-testid="secondary-actions">
                {secondary.map((s) => <button key={s.action + s.label} type="button" className={textButtonClass} disabled={busy} onClick={() => doAction(s.action)}>{s.label}</button>)}
              </div>
            )}
          </div>
        )}
      </ActionBar>
    </div>
  );
}
