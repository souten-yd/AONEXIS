import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Toggle } from "../models/formControls";
import { useAiTasks } from "../../api/aiTasks";
import { useNewsChannels, useNewsSettings, useRunDigest, useSaveChannels, useSaveNewsSettings, type NewsRuntimeSettings } from "../../api/news";
import { useExpert } from "../../components/ExpertSwitch";
import { useAuth, useToasts } from "../../stores";
import { Card, DirtyReporter, field, ghost, primary } from "./settingsUi";
import { sizeText, timeText } from "./ImagegenTiers";

const label = "block text-xs text-zinc-500";

export type RuntimePart = "update" | "imagegen" | "rag";

/** part で、どのカードを出すかを選ぶ（設定 → ニュースのタブごとに 1 つ）。 */
export function NewsRuntimeCards({ part }: { part: RuntimePart }) {
  const { data } = useNewsSettings();
  const channels = useNewsChannels();
  const paused = useAiTasks().data?.paused ?? false;
  const expert = useExpert();
  const save = useSaveNewsSettings();
  const saveChannels = useSaveChannels();
  const runDigest = useRunDigest();
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const [draft, setDraft] = useState<NewsRuntimeSettings | null>(null);
  const [interval, setInterval] = useState("");
  useEffect(() => { if (data) setDraft(data.settings); }, [data]);
  useEffect(() => { if (channels.data) setInterval(String(channels.data.interval_minutes)); }, [channels.data]);
  if (!data || !draft || !channels.data) return null;
  const weekdays = data.weekdays;
  const set = (patch: Partial<NewsRuntimeSettings>) => setDraft({ ...draft, ...patch });
  const dirty = JSON.stringify(draft) !== JSON.stringify(data.settings) || interval !== String(channels.data.interval_minutes);
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "保存できませんでした", "error");
  const commit = () => {
    save.mutate(draft, { onSuccess: () => {
      if (interval !== String(channels.data!.interval_minutes))
        saveChannels.mutate({ channels: channels.data!.channels, archive_keep: channels.data!.archive_keep, interval_minutes: Number(interval) }, { onSuccess: () => toast("保存しました", "success"), onError: fail });
      else toast("保存しました", "success");
    }, onError: fail });
  };
  const make = (period: "daily" | "weekly") => runDigest.mutate(period, {
    onSuccess: (r) => toast(r.error && !r.body ? `まとめを作りませんでした: ${r.error}` : r.fallback ? "LLM が使えなかったので、見出しの一覧のまとめを作りました" : "まとめを作りました", r.error && !r.body ? "error" : "success"),
    onError: fail,
  });
  const saveButton = canEdit && <button type="button" onClick={commit} disabled={!dirty || save.isPending || saveChannels.isPending} className={primary}>保存</button>;
  const dis = !canEdit;
  return (
    <>
      <DirtyReporter id={`runtime-${part}`} dirty={dirty} />
      {part === "update" && <>
      <Card id="news-update" title="記事を取るタイミング" hint={canEdit ? undefined : "変更には設定の管理権限が要ります。"}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>記事を取る間隔（分。15〜360）
            <input type="number" aria-label="取得の間隔" min={15} max={360} value={interval} disabled={dis} onChange={(e) => setInterval(e.target.value)} className={`${field} mt-1 w-full`} /></label>
          {expert && <label className={label}>ホームのニュースを読み直す間隔（分。1〜240）
            <input type="number" aria-label="ホームのフィードの更新の間隔" min={1} max={240} value={draft.feed_refresh_minutes} disabled={dis}
              onChange={(e) => set({ feed_refresh_minutes: Number(e.target.value) })} className={`${field} mt-1 w-full`} /></label>}
        </div>
        <div className="space-y-2">
          <Toggle label="取得しない時間帯を決める" hint="この間は記事を取りに行きません（まとめの時刻には影響しません）" value={draft.quiet.enabled} disabled={dis} onChange={(on) => set({ quiet: { ...draft.quiet, enabled: on } })} />
          {draft.quiet.enabled && (
            <div className="grid grid-cols-2 gap-2">
              <label className={label}>開始<input type="time" aria-label="取得しない時間帯の開始" value={draft.quiet.start} disabled={dis} onChange={(e) => set({ quiet: { ...draft.quiet, start: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
              <label className={label}>終わり<input type="time" aria-label="取得しない時間帯の終わり" value={draft.quiet.end} disabled={dis} onChange={(e) => set({ quiet: { ...draft.quiet, end: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
            </div>
          )}
        </div>
        {expert && draft.llm.prep_enabled && <div>
          <label className={label}>1 回の取得で下ごしらえする上限（件。1〜200）
            <input type="number" min={1} max={200} aria-label="下ごしらえの上限" data-testid="prep-max" value={draft.llm.prep_max_per_run ?? 100} disabled={dis}
              onChange={(e) => set({ llm: { ...draft.llm, prep_max_per_run: Math.max(1, Math.min(200, Number(e.target.value) || 1)) } })} className={`${field} mt-1 w-28`} /></label>
          <p className="mt-1 text-[11px] text-zinc-500 tabular-nums" data-testid="prep-calls">今日の下ごしらえの呼び出し {data.prep_calls_today ?? 0} 回</p>
        </div>}
        {saveButton}
      </Card>

      <Card id="news-digest" title="日刊・週刊のまとめ">
        <div className="grid gap-3 sm:grid-cols-2">
          {draft.digest_daily.enabled && <label className={label}>日刊の時刻
            <input type="time" aria-label="日刊の時刻" value={draft.digest_daily.time} disabled={dis} onChange={(e) => set({ digest_daily: { ...draft.digest_daily, time: e.target.value } })} className={`${field} mt-1 w-full`} /></label>}
          {draft.digest_weekly.enabled && <div className="grid grid-cols-2 gap-2">
            <label className={label}>週刊の曜日
              <select aria-label="週刊の曜日" value={draft.digest_weekly.weekday} disabled={dis} onChange={(e) => set({ digest_weekly: { ...draft.digest_weekly, weekday: Number(e.target.value) } })} className={`${field} mt-1 w-full`}>
                {weekdays.map((w, i) => <option key={w} value={i}>{w}曜日</option>)}</select></label>
            <label className={label}>週刊の時刻
              <input type="time" aria-label="週刊の時刻" value={draft.digest_weekly.time} disabled={dis} onChange={(e) => set({ digest_weekly: { ...draft.digest_weekly, time: e.target.value } })} className={`${field} mt-1 w-full`} /></label>
          </div>}
        </div>
        <p data-testid="digest-ai-note" className="text-xs leading-relaxed text-zinc-500">
          {paused ? "自動で動く作業をまとめて止めているので、時刻になっても作りません。"
            : [!draft.digest_daily.enabled && "日刊", !draft.digest_weekly.enabled && "週刊"].filter(Boolean).length > 0 ? `${[!draft.digest_daily.enabled && "日刊", !draft.digest_weekly.enabled && "週刊"].filter(Boolean).join("と")}は切です。` : ""}
          入・切とモデルは「<Link to="/settings/aitasks" className="font-semibold underline">AI を使う作業</Link>」で変えます。
        </p>
        <label className={label}>まとめの重点（1 行に 1 つ。1000 文字まで）
          <textarea aria-label="まとめの重点" data-testid="digest-focus" rows={4} maxLength={1000} value={draft.llm.digest_focus ?? ""} disabled={dis}
            placeholder={"例:\nAI 技術の最新動向\nAI モデルの最新動向"}
            onChange={(e) => set({ llm: { ...draft.llm, digest_focus: e.target.value } })} className={`${field} mt-1 !h-auto w-full py-2`} /></label>
        <p className="text-[11px] text-zinc-500" data-testid="digest-focus-note">
          まとめの先頭に必ず入れる話題です。<b>外部のモデルを選ぶと、この文も送られます</b>。未公開の情報は書かないでください。
          {(draft.llm.digest_focus ?? "").length > 0 && <span className="tabular-nums"> {draft.llm.digest_focus.length} / 1000 文字</span>}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {saveButton}
          {canEdit && <>
            <button type="button" onClick={() => make("daily")} disabled={runDigest.isPending} className={ghost}>今すぐ日刊のまとめを作る</button>
            <button type="button" onClick={() => make("weekly")} disabled={runDigest.isPending} className={ghost}>今すぐ週刊のまとめを作る</button>
          </>}
          {runDigest.isPending && <span role="status" className="text-xs text-zinc-500">作っています…</span>}
        </div>
      </Card>
      </>}

      {part === "imagegen" && <Card id="news-imagegen" title="画像の無い記事のイメージ画像（AI）" hint="取った記事に画像が無いとき、見出しからイメージ画像を作ります。ニュース専用のモデルを、この PC の CPU と RAM だけで動かし（GPU は使いません）、作り終えたらすぐ解放します。小・中・大で、速さと絵の良さを選べます。人物と文字は描かせない言い回しにしています。画面には「AI 生成のイメージ」と出ます。">
        <Toggle label="画像の無い記事に AI でイメージ画像を作る" hint="既定は切。取得のあと、新しい記事から順にまとめて作ります" value={draft.imagegen.enabled} disabled={dis} onChange={(on) => set({ imagegen: { ...draft.imagegen, enabled: on } })} />
        <fieldset className="space-y-2" disabled={dis || !draft.imagegen.enabled}>
          <legend className={label}>モデルの精度（高いほど絵は良くなりますが、遅く、容量・RAM も増えます）</legend>
          <div className="grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label="画像生成のモデルの精度">
            {(data.imagegen_tiers ?? []).map((t) => {
              const on = draft.imagegen.tier === t.id;
              return (
                <label key={t.id} data-testid={`imagegen-tier-option-${t.id}`}
                  className={`block cursor-pointer rounded-xl border p-2.5 text-xs ${on ? "border-accent-600 bg-accent-50 dark:bg-accent-600/10" : "border-zinc-200 dark:border-zinc-700"}`}>
                  <span className="flex items-center gap-2 text-sm font-semibold">
                    <input type="radio" name="imagegen-tier" value={t.id} checked={on} onChange={() => set({ imagegen: { ...draft.imagegen, tier: t.id } })} className="h-4 w-4 accent-accent-600" />
                    {t.label}{t.id === "small" && <span className="text-[10px] font-normal text-zinc-500">（速い・既定）</span>}
                  </span>
                  <span className="mt-1 block text-zinc-500">{t.note}</span>
                  <span className="mt-1 block text-zinc-500">1 枚 {timeText(t.time_seconds)} · モデル {sizeText(t.megabytes)}</span>
                  <span className="block text-zinc-500">RAM 約 {t.ram_gb}GB · 1 回 最大 {t.max_per_run} 枚</span>
                  {!t.installed && <span className="mt-1 block font-medium text-amber-700 dark:text-amber-400">未導入</span>}
                </label>
              );
            })}
          </div>
        </fieldset>
        {draft.imagegen.enabled && (data.imagegen_tiers ?? []).some((t) => t.id === draft.imagegen.tier && !t.installed) && (
          <p role="alert" data-testid="imagegen-missing" className="rounded-lg border border-amber-600/40 bg-amber-500/10 p-2 text-[11px] text-amber-800 dark:text-amber-300">
            選んだ精度のモデルが未導入です。このままでは何も作りません。機能と拡張の「ニュースの画像生成（CPU）」で、この精度のモデルを導入してください。{" "}
            <Link to="/settings/features#feature-news-imagegen" className="font-semibold underline">機能と拡張を開く</Link>
          </p>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={label}>使う CPU スレッド数（1〜16。低い優先度で動かします）
            <input type="number" aria-label="画像生成のスレッド数" min={1} max={16} value={draft.imagegen.threads} disabled={dis || !draft.imagegen.enabled}
              onChange={(e) => set({ imagegen: { ...draft.imagegen, threads: Number(e.target.value) } })} className={`${field} mt-1 w-full`} /></label>
          <label className={label}>1 回の取得で作る枚数の上限（1〜100。精度ごとの上限も効きます）
            <input type="number" aria-label="画像生成の件数" min={1} max={100} value={draft.imagegen.max_per_run} disabled={dis || !draft.imagegen.enabled}
              onChange={(e) => set({ imagegen: { ...draft.imagegen, max_per_run: Number(e.target.value) } })} className={`${field} mt-1 w-full`} /></label>
        </div>
        {saveButton}
      </Card>}

      {part === "rag" && <Card id="news-rag" title="検索（RAG）への蓄積" hint="取った記事を知識基盤（分野「ニュース」。公開情報）へ貯め、Knowledge の横断検索・AI アシスタントの知識の道具・ニュースの「意味で探す」に使います。ニュースのデータベース（news.sqlite3）とは別のファイルです。">
        <Toggle label="取った記事を RAG に貯める" hint="題・抜粋・出どころ・URL・日付・チャンネル・話題の語を 1 記事 1 文書に（同じ URL は更新）" value={draft.rag.enabled} disabled={dis} onChange={(on) => set({ rag: { ...draft.rag, enabled: on } })} />
        <Toggle label="本文も取り込む" hint="記事のページを読んで足します（外へ通信します。1 回の取得で 30 件まで。既定は切）" value={draft.rag.fulltext} disabled={dis || !draft.rag.enabled} onChange={(on) => set({ rag: { ...draft.rag, fulltext: on } })} />
        <label className={label}>古い記事をニュースのデータベースから消すとき
          <select aria-label="古い記事を消すときの RAG" value={draft.rag.on_prune} disabled={dis} onChange={(e) => set({ rag: { ...draft.rag, on_prune: e.target.value as "keep" | "delete" } })} className={`${field} mt-1 w-full`}>
            <option value="keep">RAG には残す（アーカイブの串刺し検索に使える）</option>
            <option value="delete">RAG からも一緒に消す</option>
          </select></label>
        {saveButton}
      </Card>}
    </>
  );
}
