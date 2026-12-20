/** 設定の「守りと費用」›「資料の区分」（2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように」）。
 *
 * 資料のカテゴリ（どこから来た・どんな種類の資料か）ごとに、公開／守る資料／自分の案件／AI 利用不可のどれに当たるかを選ぶ。
 * 判定は backend の資料の関所（knowledge/access_gate）の 1 か所で、ここは表を読み書きするだけ。ふだんは区分の選択だけ。
 * 条件・順番・行の追加はエキスパートで開く。AI 利用不可を緩める保存は、理由を見せて確かめる。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../../api/client";
import {
  accessRulesKey, fetchAccessRules, resetAccessRules, saveAccessRules,
  type AccessCategory, type AccessClass, type AccessRulesReport, type AccessWhenValue,
} from "../../api/knowledge";
import { useToasts } from "../../stores";
import { Skeleton } from "../../components/ui";
import { ExpertHint, useExpert } from "../../components/ExpertSwitch";
import { AccessCategoryDetail } from "./AccessCategoryDetail";
import { ExpertBadge, SettingsCard, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

const FACT_LABEL: Record<string, string> = {
  shard: "分野", kind: "種類", collection: "資料集", sensitivity: "公開の区分", ai_use: "AI 利用", protected: "守る資料", patent_idea: "自分の案件",
};
const VALUE_LABEL: Record<string, string> = {
  confidential: "非公開", public: "公開", allowed: "可", local_only: "手元の AI だけ", prohibited: "不可", true: "はい", false: "いいえ",
  general: "一般", patents: "特許", standards: "規格", news: "ニュース",
};
const CLASS_TONE: Record<AccessClass, string> = {
  public: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200",
  protected: "bg-sky-500/15 text-sky-800 dark:text-sky-300",
  patent_idea: "bg-violet-500/15 text-violet-800 dark:text-violet-300",
  license_prohibited: "bg-red-500/15 text-red-800 dark:text-red-300",
};

const lab = (v: string | boolean) => VALUE_LABEL[String(v)] ?? String(v);

/** 条件を 1 文にする（空は「どれにも当たらない資料」）。 */
export function describeWhen(when: Record<string, AccessWhenValue>): string {
  const parts = Object.entries(when).map(([fact, want]) => {
    const negate = typeof want === "object" && !Array.isArray(want);
    const inner = negate ? (want as { not: AccessWhenValue }).not : want;
    const values = (Array.isArray(inner) ? inner : [inner]).map((v) => lab(v as string | boolean)).join(" か ");
    return `${FACT_LABEL[fact] ?? fact}が${values}${negate ? " 以外" : ""}`;
  });
  return parts.length ? parts.join("、かつ ") : "どれにも当たらない資料すべて";
}

type Draft = AccessCategory[];
const stable = (v: unknown): string => JSON.stringify(v, (_k, x) => (x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).sort(([a], [b]) => a.localeCompare(b))) : x));
const plain = ({ count: _count, custom: _custom, ...row }: AccessCategory & { count?: number; custom?: boolean }): AccessCategory => row;
const classLabel = (data: AccessRulesReport, id: AccessClass) => data.classes.find((c) => c.id === id)?.label ?? id;

export function AccessCategories() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const { data, isError } = useQuery({ queryKey: accessRulesKey, queryFn: fetchAccessRules });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string[] | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  useEffect(() => { if (!data) return; setDraft(null); }, [data]);

  const done = (next: AccessRulesReport, message: string) => {
    qc.setQueryData(accessRulesKey, next); setDraft(null); setConfirm(null); setProblems([]); show(message);
  };
  const save = useMutation({
    mutationFn: ({ rows, ok }: { rows: Draft; ok: boolean }) => saveAccessRules(rows, ok),
    onSuccess: (next) => done(next, "資料の区分を保存しました"),
    onError: (e) => {
      const d = e instanceof ApiError ? (e.detail as { reasons?: string[]; problems?: string[] } | undefined) : undefined;
      if (e instanceof ApiError && e.status === 409 && d?.reasons) { setConfirm(d.reasons); return; }
      if (e instanceof ApiError && e.status === 422 && d?.problems) { setProblems(d.problems); return; }
      show(e instanceof Error ? e.message : "保存できませんでした", "error");
    },
  });
  const reset = useMutation({
    mutationFn: resetAccessRules, onSuccess: (next) => done(next, "既定の表へ戻しました"),
    onError: (e) => show(e instanceof Error ? e.message : "戻せませんでした", "error"),
  });

  if (isError) return <p className="text-sm text-zinc-500">資料の区分の表を読み込めませんでした。</p>;
  if (!data) return <Skeleton className="h-40 rounded-2xl" />;
  const rows: Draft = draft ?? data.categories.map(plain);
  const defaults = new Map(data.default_categories.map((r) => [r.id, r]));
  const isCustom = (r: AccessCategory) => !defaults.has(r.id) || stable(plain(r)) !== stable(plain(defaults.get(r.id)!));
  const counts = new Map(data.categories.map((r) => [r.id, r.count]));
  const modified = draft !== null;
  const set = (next: Draft) => { setDraft(next); setConfirm(null); setProblems([]); };
  const setClass = (id: string, cls: AccessClass) => set(rows.map((r) => (r.id === id ? { ...r, class: cls } : r)));
  const move = (i: number, d: -1 | 1) => { const next = [...rows]; [next[i], next[i + d]] = [next[i + d], next[i]]; set(next); };
  const replaceRow = (next: AccessCategory) => set(rows.map((r) => (r.id === next.id ? next : r)));
  const resetRow = (id: string) => { const d = defaults.get(id); if (d) replaceRow(d); };
  const remove = (id: string) => set(rows.filter((r) => r.id !== id));
  const last = rows.length - 1;

  return (
    <SettingsCard title="資料の区分" testId="guard-categories" badge={data.override ? <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-normal text-amber-700 dark:text-amber-300">変更あり</span> : undefined}
      description="資料のカテゴリごとに、どの区分として扱うかを選びます。区分の意味は下の凡例のとおりです。上の行から順に当てはめ、最初に当たった行が決めます。">
      {data.problems.length > 0 && (
        <p role="status" className="mb-2 rounded-xl border border-amber-300 bg-amber-50/70 p-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/20 dark:text-amber-200">
          保存された表に問題があったため、既定の表で動いています: {data.problems.join(" / ")}
        </p>
      )}
      <dl className="mb-3 space-y-1.5 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/40" aria-label="区分の説明" data-testid="categories-legend">
        {data.classes.map((c) => (
          <div key={c.id} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <dt className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] ${CLASS_TONE[c.id]}`}>{c.label}</dt>
            <dd className={`min-w-0 flex-1 basis-48 ${settingsHintClass}`}>{c.hint}</dd>
          </div>
        ))}
      </dl>
      <ul className="divide-y divide-zinc-100 dark:divide-zinc-800" aria-label="資料のカテゴリと区分" data-testid="categories-list">
        {rows.map((r, i) => (
          <li key={r.id} className="py-3 first:pt-0 last:pb-0" data-category-row={r.id}>
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
              <div className="min-w-0 flex-1 basis-44">
                <p className="text-sm">{r.label || r.id}</p>
                <p className={`mt-0.5 ${settingsHintClass}`} data-category-count>
                  {(counts.get(r.id) ?? 0).toLocaleString()} 件が当てはまります{modified && !counts.has(r.id) ? "（保存すると数えます）" : ""}
                </p>
                {expert && <p className={`mt-0.5 break-words ${settingsHintClass}`} data-category-when>{describeWhen(r.when)}</p>}
              </div>
              <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">
                {isCustom(r) && <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] text-amber-700 dark:text-amber-300" data-category-custom>カスタム</span>}
                <span className={`rounded-full px-2 py-0.5 text-[11px] ${CLASS_TONE[r.class]}`} data-category-badge>{classLabel(data, r.class)}</span>
                <select aria-label={`${r.label || r.id}の区分`} value={r.class} onChange={(e) => setClass(r.id, e.target.value as AccessClass)} className={settingsSelectClass}>
                  {data.classes.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
                </select>
              </div>
            </div>
            <button type="button" onClick={() => setOpen(open === r.id ? null : r.id)} aria-expanded={open === r.id} data-testid={`category-open-${r.id}`}
              className="mt-2 min-h-11 rounded-lg border border-zinc-300 px-3 text-xs dark:border-zinc-700">{open === r.id ? "詳細を閉じる" : "取得の処理と保護の方針を開く"}</button>
            {open === r.id && <AccessCategoryDetail row={r} report={data} onChange={replaceRow} onReset={() => resetRow(r.id)} />}
            {expert && (
              <div className="mt-2 flex flex-wrap items-center gap-2" data-category-expert>
                {r.why && <p className={`w-full ${settingsHintClass}`}>{r.why}</p>}
                <button type="button" disabled={i === 0 || i === last} onClick={() => move(i, -1)} aria-label={`${r.label || r.id}を上へ`} className="min-h-11 rounded-lg border border-zinc-300 px-3 text-xs disabled:opacity-40 dark:border-zinc-700">上へ</button>
                <button type="button" disabled={i >= last - 1} onClick={() => move(i, 1)} aria-label={`${r.label || r.id}を下へ`} className="min-h-11 rounded-lg border border-zinc-300 px-3 text-xs disabled:opacity-40 dark:border-zinc-700">下へ</button>
                <button type="button" disabled={i === last} onClick={() => remove(r.id)} aria-label={`${r.label || r.id}を消す`} className="min-h-11 rounded-lg border border-zinc-300 px-3 text-xs disabled:opacity-40 dark:border-zinc-700">この行を消す</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {expert && <AddRow report={data} onAdd={(row) => set([...rows.slice(0, last), row, rows[last]])} existing={rows.map((r) => r.id)} />}
      {problems.length > 0 && (
        <ul role="alert" className="mt-3 list-disc rounded-xl border border-red-300 bg-red-50/70 p-3 pl-6 text-xs text-red-800 dark:border-red-900 dark:bg-red-950/20 dark:text-red-200" data-testid="categories-problems">
          {problems.map((p) => <li key={p}>{p}</li>)}
        </ul>
      )}
      {confirm && (
        <div role="alertdialog" aria-label="AI 利用不可の扱いの確認" data-testid="categories-confirm"
          className="mt-3 rounded-xl border border-red-300 bg-red-50/70 p-3 text-sm text-red-900 dark:border-red-900 dark:bg-red-950/20 dark:text-red-200">
          <p className="font-medium">守る資料・AI 利用不可の扱いを緩める変更です</p>
          <ul className="mt-1 list-disc pl-5 text-xs leading-relaxed">{confirm.map((c) => <li key={c}>{c}</li>)}</ul>
          <p className="mt-2 text-xs leading-relaxed">購入した規格などの規約は、AI への入力・利用全般を禁じています。契約などで許されたと確かめてから、緩めてください。禁止ではなく、あなたが決めることです。</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" onClick={() => save.mutate({ rows, ok: true })} disabled={save.isPending} data-testid="categories-confirm-save"
              className="min-h-11 rounded-xl bg-red-700 px-4 text-sm font-medium text-white disabled:opacity-50">確かめた上で保存する</button>
            <button type="button" onClick={() => setConfirm(null)} className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700">やめる</button>
          </div>
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button type="button" disabled={!modified || save.isPending} onClick={() => save.mutate({ rows, ok: false })} data-testid="categories-save"
          className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">保存</button>
        {modified && <button type="button" onClick={() => set(data.categories.map(plain))} className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700">取り消す</button>}
        {data.override && !modified && <button type="button" disabled={reset.isPending} onClick={() => reset.mutate()} data-testid="categories-reset" className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700">既定の表へ戻す</button>}
        <span className={settingsHintClass}>全部で {data.total.toLocaleString()} 件の資料</span>
      </div>
      <p className={`mt-2 ${settingsHintClass}`}>変えた内容は保存するとすぐ効き、監査に残ります（資料の中身は残しません）。</p>
      <ExpertHint items={["条件・順番・行の追加"]} className="mt-3" />
    </SettingsCard>
  );
}

/** エキスパート: 条件つきの行を足す（最後の「どれにも当たらない」行の前に入る）。 */
function AddRow({ report, onAdd, existing }: { report: AccessRulesReport; onAdd: (row: AccessCategory) => void; existing: string[] }) {
  const [label, setLabel] = useState("");
  const [fact, setFact] = useState("shard");
  const [value, setValue] = useState("");
  const [negate, setNegate] = useState(false);
  const [cls, setCls] = useState<AccessClass>("protected");
  const options: string[] | null = fact in report.facts ? (report.facts as Record<string, string[]>)[fact] : fact === "protected" || fact === "patent_idea" ? ["true", "false"] : null;
  const first = options?.[0] ?? "";
  const chosen = value && (options === null || options.includes(value)) ? value : first;
  const add = () => {
    if (!chosen.trim()) return;
    const typed: string | boolean = fact === "protected" || fact === "patent_idea" ? chosen === "true" : chosen.trim();
    let id = `custom-${fact}-${String(typed).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "x"}`.slice(0, 50);
    for (let n = 2; existing.includes(id); n += 1) id = `${id.replace(/-\d+$/, "")}-${n}`;
    onAdd({ id, processing: {}, protection: {}, label: label.trim() || `${FACT_LABEL[fact]}が${lab(typed)}${negate ? " 以外" : ""}`, when: { [fact]: negate ? { not: typed } : typed }, class: cls, why: "管理者が足した行", basis: "" });
    setLabel(""); setValue("");
  };
  return (
    <div className="mt-3 rounded-xl border border-dashed border-zinc-300 p-3 dark:border-zinc-700" data-testid="categories-add">
      <p className="flex items-center gap-2 text-xs font-medium">行を足す <ExpertBadge /></p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input aria-label="行の名前" placeholder="名前（省略できます）" value={label} onChange={(e) => setLabel(e.target.value)} className={`${settingsInputClass} sm:w-48`} maxLength={120} />
        <select aria-label="条件の事実" value={fact} onChange={(e) => { setFact(e.target.value); setValue(""); }} className={settingsSelectClass}>
          {Object.keys(FACT_LABEL).map((f) => <option key={f} value={f}>{FACT_LABEL[f]}</option>)}
        </select>
        {options ? (
          <select aria-label="条件の値" value={chosen} onChange={(e) => setValue(e.target.value)} className={settingsSelectClass}>
            {options.map((o) => <option key={o} value={o}>{lab(o)}</option>)}
          </select>
        ) : <input aria-label="条件の値" placeholder="資料集の名前" value={value} onChange={(e) => setValue(e.target.value)} className={`${settingsInputClass} sm:w-48`} maxLength={120} />}
        <label className="flex min-h-11 items-center gap-1.5 text-xs"><input type="checkbox" checked={negate} onChange={(e) => setNegate(e.target.checked)} />以外</label>
        <select aria-label="区分" value={cls} onChange={(e) => setCls(e.target.value as AccessClass)} className={settingsSelectClass}>
          {report.classes.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select>
        <button type="button" onClick={add} data-testid="categories-add-button" className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700">足す</button>
      </div>
      <p className={`mt-1 ${settingsHintClass}`}>足した行は「どれにも当たらない」行の前に入ります。順番は上へ・下へで変えられます。保存するまで効きません。</p>
    </div>
  );
}
