import { useNoesisMain, useSaveNoesisAi, useSetNoesisMain, type NoesisAiPatch, type NoesisBrief, type NoesisRoute } from "../../api/aiTasks";
import { useLlmOptions, useSendHubSecret } from "../../api/news";
import { useAuth, useToasts } from "../../stores";
import { SettingRow, SettingRows, SettingsCard, SwitchRow, settingsHintClass, settingsSelectClass } from "../settings/primitives";
import { ghost } from "./settingsUi";

const ROUTES: { id: NoesisRoute; title: string; hint: string }[] = [
  { id: "aonexis_first", title: "AONEXIS を先に", hint: "つながらないときは OpenRouter" },
  { id: "openrouter_first", title: "OpenRouter を先に", hint: "使えないときは AONEXIS" },
  { id: "aonexis", title: "AONEXIS だけ", hint: "外の AI は使いません" },
  { id: "openrouter", title: "OpenRouter だけ", hint: "この PC の AI は使いません" },
];
const MACHINE: Record<string, string> = { linux: "Linux", qnap: "QNAP" };
const PREFIX = "cloud:openrouter/";
const nameOf = (l: NoesisBrief) => `${MACHINE[l.platform] ?? (l.platform || "Noesis")}（${l.url.replace(/^https?:\/\//, "")}）`;
const amber = "rounded-lg border border-amber-600/40 bg-amber-500/10 p-2.5 text-xs leading-relaxed text-amber-900 dark:text-amber-200";

/** メインの Noesis（AONEXIS の LLM を使える 1 台）と、その AI の行き先・モデル・作業の入切。値の置き場は Noesis の側で、ここから読み書きする。押したらその場で保存する。 */
export function NoesisMainCard() {
  const q = useNoesisMain();
  const save = useSaveNoesisAi();
  const setMain = useSetNoesisMain();
  const sendKey = useSendHubSecret();
  const options = useLlmOptions().data;
  const toast = useToasts((s) => s.show);
  const canEdit = useAuth((s) => s.can)("settings.manage");
  const title = "メインの Noesis の AI";
  if (!q.data) return q.isError ? <SettingsCard title={title}><p role="alert" className="text-sm">読み込めませんでした。<button type="button" className={`${ghost} ml-2`} onClick={() => void q.refetch()}>もう一度試す</button></p></SettingsCard> : null;
  const { main, links, ai, mode, error, two_primaries: two } = q.data;
  if (!main) return null;      // つないでいなければ、下の「つなぐ」だけを見せる
  const busy = !canEdit || save.isPending || setMain.isPending;
  const fail = (e: unknown) => toast(e instanceof Error ? e.message : "できませんでした", "error");
  const put = (patch: NoesisAiPatch) => save.mutate(patch, { onError: fail, onSuccess: (r) => { if (r.warnings?.length) toast(`ほかの Noesis（${r.warnings.length} 台）へは配れませんでした: ${r.warnings[0].error}`, "error"); } });
  const usesHere = ai !== null && ai.route !== "openrouter";
  const usesCloud = ai !== null && ai.route !== "aonexis";
  const cloud = (options?.cloud ?? []).filter((m) => m.id.startsWith(PREFIX)).map((m) => ({ ...m, id: m.id.slice(PREFIX.length) }));
  const local = options?.local ?? [{ id: "auto", name: "auto" }];
  return (
    <SettingsCard title={title} testId="noesis-main" description="AONEXIS の AI を使えるのは、メインの Noesis 1 台だけです。ほかの Noesis からの要求は断ります。">
      <div className="space-y-4">
        {two && <p role="alert" data-testid="noesis-two-primaries" className={amber}>Noesis が 2 台とも「正本」になっています。このままだと記事が別々にたまります。Noesis の 設定 → 同期 で、どちらか 1 台を写しに戻してください{mode === "" && "（それまでは、新しく正本になった方をメインとして扱います）"}。</p>}
        <SettingRow label="メイン" hint={mode === "" ? "正本が入れ替わると、自動でついて行きます" : "この 1 台に固定しています"} htmlFor="noesis-main-select">
          <select id="noesis-main-select" data-testid="noesis-main-select" value={mode} disabled={busy} onChange={(e) => setMain.mutate(e.target.value, { onError: fail })} className={settingsSelectClass}>
            <option value="">自動（いまは {nameOf(main)}）</option>
            {links.map((l) => <option key={l.id} value={l.id}>{nameOf(l)}</option>)}
          </select>
        </SettingRow>
        {error && <p role="alert" data-testid="noesis-ai-error" className={amber}>{error}</p>}
        {ai && <>
          <SwitchRow label="Noesis の AI を使う" hint={ai.paused ? "Noesis の AI の作業をすべて止めています。作業ごとの入・切は覚えています" : "切にすると、下の作業をまとめて止めます"} ariaLabel="Noesis の AI を使う" checked={!ai.paused} disabled={busy} onChange={(on) => put({ paused: !on })} data-testid="noesis-ai-power" />
          <fieldset disabled={busy} className="space-y-2">
            <legend className="text-sm">どの AI を使うか</legend>
            <div role="radiogroup" aria-label="Noesis が使う AI" className="grid gap-2 sm:grid-cols-2">
              {ROUTES.map((r) => (
                <label key={r.id} className={`flex min-h-11 cursor-pointer items-start gap-3 rounded-xl border px-3 py-2.5 ${ai.route === r.id ? "border-accent-600 bg-accent-50 dark:bg-accent-600/10" : "border-zinc-200 dark:border-zinc-700"}`}>
                  <input type="radio" name="noesis-route" data-testid={`noesis-route-${r.id}`} checked={ai.route === r.id} onChange={() => put({ route: r.id })} className="mt-0.5 h-5 w-5 shrink-0 accent-accent-600" />
                  <span className="min-w-0"><span className="block text-sm font-medium">{r.title}</span><span className={`block ${settingsHintClass}`}>{r.hint}</span></span>
                </label>
              ))}
            </div>
          </fieldset>
          {usesHere && !(main.gateway_key && ai.aonexis.key_set) && <div role="status" data-testid="noesis-key-missing" className={`${amber} flex flex-wrap items-center gap-2`}>
            <span className="min-w-0 flex-1 basis-48">この Noesis へ、AONEXIS を使うための鍵がまだ渡っていません。</span>
            <button type="button" className={ghost} disabled={busy} onClick={() => put({ route: ai.route })}>鍵を渡す</button></div>}
          {usesCloud && !ai.openrouter.key_set && <div role="status" data-testid="noesis-openrouter-missing" className={`${amber} flex flex-wrap items-center gap-2`}>
            <span className="min-w-0 flex-1 basis-48">この Noesis に OpenRouter の鍵が入っていません。</span>
            <button type="button" className={ghost} disabled={busy || sendKey.isPending} onClick={() => sendKey.mutate(undefined, { onSuccess: () => { toast("OpenRouter の鍵を渡しました", "success"); void q.refetch(); }, onError: fail })}>AONEXIS の鍵を渡す</button></div>}
          <div className="grid gap-3 sm:grid-cols-2">
            {usesHere && <label className="block text-xs text-zinc-500 dark:text-zinc-400">AONEXIS のモデル
              <select data-testid="noesis-aonexis-model" value={ai.aonexis.model} disabled={busy} onChange={(e) => put({ aonexis_model: e.target.value })} className={`${settingsSelectClass} mt-1 w-full text-zinc-900 dark:text-zinc-100`}>
                {!local.some((m) => m.id === ai.aonexis.model) && <option value={ai.aonexis.model}>{ai.aonexis.model}</option>}
                {local.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
              </select></label>}
            {usesCloud && <label className="block text-xs text-zinc-500 dark:text-zinc-400">OpenRouter のモデル
              <select data-testid="noesis-openrouter-model" value={ai.openrouter.model} disabled={busy} onChange={(e) => put({ openrouter_model: e.target.value })} className={`${settingsSelectClass} mt-1 w-full text-zinc-900 dark:text-zinc-100`}>
                {!cloud.some((m) => m.id === ai.openrouter.model) && <option value={ai.openrouter.model}>{ai.openrouter.model}</option>}
                {cloud.map((m) => <option key={m.id} value={m.id}>{m.free ? "無料" : "有料"} · {m.name}</option>)}
              </select></label>}
          </div>
          <SettingRows>
            {ai.tasks.map((t) => (
              <SwitchRow key={t.id} label={<span className={t.parent ? "pl-3" : ""}>{t.label}</span>} ariaLabel={`Noesis: ${t.label}`} checked={t.enabled} disabled={busy || t.blocked} data-testid={`noesis-task-${t.id}`}
                hint={<span className={t.parent ? "block pl-3" : ""}>{t.blocked ? `「${ai.tasks.find((x) => x.id === t.parent)?.label ?? ""}」が切なので動きません` : t.description}</span>} onChange={(on) => put({ tasks: { [t.id]: on } })} />
            ))}
          </SettingRows>
          {ai.today && <p className={`${settingsHintClass} tabular-nums`}>今日の呼び出し: AONEXIS {ai.today.aonexis} 回・OpenRouter {ai.today.openrouter} / {ai.today.openrouter_limit} 回{ai.today.failed > 0 && `・失敗 ${ai.today.failed} 回`}</p>}
        </>}
      </div>
    </SettingsCard>
  );
}
