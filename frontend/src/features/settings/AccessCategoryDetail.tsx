/** 資料の区分の「行の詳細」（2026-12-20 利用者「データ取得処理と保護方針を設定で変えられるように。部類ごとに詳細設定を制限なく」）。
 *
 * 区分（公開・守る資料・自分の案件・AI 利用不可）は詳しい値の雛形。行はその雛形を項目ごとに上書きする。
 * - 取得の処理: 本文を保存・全文検索・埋め込み・手元の VLM・Noesis へ同期する範囲・Noesis から問える。
 * - 保護の方針: 呼び手（人・手元の AI・外部のモデル）× 用途ごとの扱い。
 * 雛形と同じ値に戻すと上書きは消える。上書きのある項目は「雛形から変更」の印を出す。320px では縦に並べる。 */
import type { AccessAction, AccessCategory, AccessClass, AccessProcessing, AccessProtection, AccessRulesReport, NoesisSync } from "../../api/knowledge";
import { settingsHintClass, settingsSelectClass } from "./primitives";

const SYNC_LABEL: Record<NoesisSync, string> = { no: "同期しない", auto: "公開の区分で選ぶ", public: "公開の分野へ", vault: "金庫の分野へ" };
const PURPOSE_LABEL: Record<string, string> = {
  llm_context: "LLM に渡す", vector_index: "埋め込み（検索用）", noesis_query: "Noesis に問う", export: "書き出す", store: "本文を保存", fts: "全文検索",
};
const TIER_LABEL: Record<string, string> = { human: "人（画面）", local: "手元の AI", external: "外部のモデル" };
const ACTION_LABEL: Record<AccessAction, string> = { allow: "出す", allow_and_lock: "出して鍵を付ける", require_lock: "鍵があるときだけ", deny: "出さない" };
const MARK = <span className="ml-1 rounded-full bg-accent-600/15 px-1.5 py-0.5 text-[10px] font-medium text-accent-700 dark:text-accent-300" data-changed>雛形から変更</span>;

export function AccessCategoryDetail({ row, report, onChange, onReset }: {
  row: AccessCategory; report: AccessRulesReport; onChange: (next: AccessCategory) => void; onReset: () => void;
}) {
  const cls: AccessClass = row.class;
  const preset = report.presets[cls];
  const setProc = (key: keyof AccessProcessing, value: boolean | NoesisSync) => {
    const processing: AccessProcessing = { ...row.processing, [key]: value };
    if (preset.processing[key] === value) delete processing[key];       // 雛形と同じなら上書きを消す
    onChange({ ...row, processing });
  };
  const setProt = (purpose: string, tier: string, action: AccessAction) => {
    const protection: AccessProtection = { ...row.protection, [purpose]: { ...(row.protection[purpose] ?? {}), [tier]: action } };
    if (preset.protection[purpose]?.[tier] === action) {
      delete protection[purpose][tier];
      if (Object.keys(protection[purpose]).length === 0) delete protection[purpose];
    }
    onChange({ ...row, protection });
  };
  return (
    <div className="mt-3 space-y-4 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid={`category-detail-${row.id}`}>
      <section aria-label="取得の処理">
        <h4 className="text-xs font-semibold">取得の処理</h4>
        <p className={`mt-0.5 ${settingsHintClass}`}>資料を取り込むとき・使うときの処理です。区分「{report.classes.find((c) => c.id === cls)?.label}」の雛形から始まり、項目ごとに変えられます。</p>
        <div className="mt-2 divide-y divide-zinc-100 dark:divide-zinc-800">
          {report.processing_keys.map((k) => {
            const value = row.processing[k.id] ?? preset.processing[k.id];
            const changed = row.processing[k.id] !== undefined;
            return (
              <label key={k.id} className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2" data-processing={k.id}>
                <span className="min-w-0 flex-1 basis-40 text-sm">{k.label}{changed && MARK}</span>
                {k.kind === "bool" ? (
                  <input type="checkbox" checked={Boolean(value)} onChange={(e) => setProc(k.id, e.target.checked)} aria-label={`${row.label || row.id}: ${k.label}`} className="h-6 w-6 shrink-0" />
                ) : (
                  <select value={String(value)} onChange={(e) => setProc(k.id, e.target.value as NoesisSync)} aria-label={`${row.label || row.id}: ${k.label}`} className={settingsSelectClass}>
                    {report.noesis_sync_values.map((v) => <option key={v} value={v}>{SYNC_LABEL[v]}</option>)}
                  </select>
                )}
              </label>
            );
          })}
        </div>
      </section>
      <section aria-label="保護の方針">
        <h4 className="text-xs font-semibold">保護の方針</h4>
        <p className={`mt-0.5 ${settingsHintClass}`}>だれに（人・手元の AI・外部のモデル）、何のために出すかの扱いです。外へ出す・緩める変更は、保存のときに理由を確かめます。</p>
        <div className="mt-2 space-y-3">
          {report.purposes.map((purpose) => (
            <fieldset key={purpose} className="min-w-0" data-protection={purpose}>
              <legend className="text-sm">{PURPOSE_LABEL[purpose] ?? purpose}</legend>
              <div className="mt-1 grid grid-cols-1 gap-2 sm:grid-cols-3">
                {["human", "local", "external"].map((tier) => {
                  const value = row.protection[purpose]?.[tier] ?? preset.protection[purpose]?.[tier];
                  const changed = row.protection[purpose]?.[tier] !== undefined;
                  return (
                    <label key={tier} className="block min-w-0 text-xs text-zinc-600 dark:text-zinc-300" data-tier={tier}>
                      <span className="block">{TIER_LABEL[tier]}{changed && MARK}</span>
                      <select value={value} onChange={(e) => setProt(purpose, tier, e.target.value as AccessAction)} className={`${settingsSelectClass} mt-1 w-full`}
                        aria-label={`${row.label || row.id}: ${PURPOSE_LABEL[purpose] ?? purpose}（${TIER_LABEL[tier]}）`}>
                        {report.actions.map((a) => <option key={a} value={a}>{ACTION_LABEL[a]}</option>)}
                      </select>
                    </label>
                  );
                })}
              </div>
            </fieldset>
          ))}
        </div>
      </section>
      <button type="button" onClick={onReset} data-testid={`category-reset-${row.id}`} className="min-h-11 rounded-xl border border-zinc-300 px-4 text-sm dark:border-zinc-700">この行を既定へ戻す</button>
    </div>
  );
}
