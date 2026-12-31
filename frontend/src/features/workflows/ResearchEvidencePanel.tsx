/** 完了した公開学術調査の件数のみ。本文・検索語・URL・ID をコピーしない。 */
import { useContext, useState } from "react";
import { ConversationLockContext } from "./ConversationLock";
import { writeClipboard } from "../../lib/clipboard";

const STAGE_KEYS = ["rows", "known_gather_keys", "unidentified_or_duplicate_rows", "admitted_text_prefix_rows"] as const;
const DELTA_KEYS = ["retained_keys", "removed_keys", "added_keys", "retained_keys_changed_snippet",
  "retained_keys_lost_admitted_prefix", "removed_keys_with_admitted_prefix", "added_keys_with_admitted_prefix"] as const;
const ROOT_KEYS = ["discovered_rows", "read_scheduled_sources", "admitted_text_sources"] as const;
type Stage = Record<(typeof STAGE_KEYS)[number], number>;
type Delta = Record<(typeof DELTA_KEYS)[number], number>;
const countLimit = 1_000_000;
function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}
function counts<K extends string>(value: unknown, keys: readonly K[]): Record<K, number> | null {
  const row = object(value);
  if (!row) return null;
  const output = {} as Record<K, number>;
  for (const key of keys) {
    const n = Object.prototype.hasOwnProperty.call(row, key) ? row[key] : undefined;
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n < 0 || n > countLimit) return null;
    output[key] = n;
  }
  return output;
}
function saneStage(s: Stage): boolean {
  return s.known_gather_keys + s.unidentified_or_duplicate_rows === s.rows && s.admitted_text_prefix_rows <= s.known_gather_keys;
}
function saneDelta(d: Delta, before: Stage, after: Stage): boolean {
  return d.retained_keys + d.removed_keys === before.known_gather_keys
    && d.retained_keys + d.added_keys === after.known_gather_keys
    && d.retained_keys_changed_snippet <= d.retained_keys && d.retained_keys_lost_admitted_prefix <= d.retained_keys
    && d.removed_keys_with_admitted_prefix <= d.removed_keys && d.added_keys_with_admitted_prefix <= d.added_keys;
}

/** 既知のカウンタと固定状態だけを再構成。未知の項目を表示・書き出しに流さない。 */
export function evidenceStageCounts(value: unknown) {
  const root = object(value);
  if (!root) return null;
  // These are the exact honest states in #1280, not arbitrary strings or claims.
  if (root.receipt_attestation !== "not_available" || root.edition_attestation !== "not_measured" || root.facet_attestation !== "not_measured") return null;
  const totals = counts(root, ROOT_KEYS), usable = counts(root.usable, STAGE_KEYS), selected = counts(root.selected, STAGE_KEYS);
  const final = counts(root.final, STAGE_KEYS), selection = counts(root.usable_to_selected, DELTA_KEYS), conclusion = counts(root.selected_to_final, DELTA_KEYS);
  if (!totals || !usable || !selected || !final || !selection || !conclusion) return null;
  if (![usable, selected, final].every(saneStage) || !saneDelta(selection, usable, selected) || !saneDelta(conclusion, selected, final)) return null;
  return { schema: "research-evidence-stages/v1" as const, ...totals, usable, selected, final,
    usable_to_selected: selection, selected_to_final: conclusion,
    receipt_attestation: "not_available" as const, edition_attestation: "not_measured" as const, facet_attestation: "not_measured" as const };
}

export function ResearchEvidencePanel({ value, hidden = false }: { value: unknown; hidden?: boolean }) {
  const scope = useContext(ConversationLockContext);
  const [copied, setCopied] = useState("");
  // Old public messages may remain in a conversation that was subsequently locked.
  const data = !hidden && scope?.locked === false && scope.publicDiagnostics === true ? evidenceStageCounts(value) : null;
  if (!data) return null;
  const rows: [string, Stage][] = [["利用可能", data.usable], ["回答入力の資料", data.selected], ["最終資料", data.final]];
  const changes: [string, Delta][] = [["選択時", data.usable_to_selected], ["最終化時", data.selected_to_final]];
  return <section data-research-evidence-stages aria-label="資料選択の診断" className="mt-2 min-w-0 border-t border-zinc-200 pt-2 dark:border-zinc-700">
    <h4 className="font-semibold">資料選択の診断（件数のみ）</h4>
    <p className="mt-1 tabular-nums">発見 {data.discovered_rows} 件 · 本文読む予定 {data.read_scheduled_sources} 件 · 本文採用 {data.admitted_text_sources} 件</p>
    <p className="mt-1 text-zinc-500">本文採用は取得証跡や原典・根拠の確認ではありません。読む予定は通信回数ではありません。</p>
    <ul className="mt-1 space-y-1 tabular-nums">
      {rows.map(([label, row]) => <li key={label} className="flex flex-wrap justify-between gap-x-2"><span>{label}</span><span>{row.rows} 件（採用本文の先頭一致 {row.admitted_text_prefix_rows} 件）</span></li>)}
    </ul>
    <ul className="mt-2 space-y-1 tabular-nums">
      {changes.map(([label, row]) => <li key={label}>{label}: 維持 {row.retained_keys} · 除外 {row.removed_keys} · 追加 {row.added_keys} · 同一キー本文変更 {row.retained_keys_changed_snippet} · 本文一致の喪失 {row.retained_keys_lost_admitted_prefix}</li>)}
    </ul>
    <p className="mt-1">取得証跡: 未提供 · 版・根拠充足率: 未計測</p>
    <button type="button" className="mt-1 min-h-11 rounded-lg border border-zinc-300 px-3 text-left font-medium dark:border-zinc-600"
      onClick={() => { void writeClipboard(JSON.stringify(data, null, 2)).then(ok => setCopied(ok ? "件数の診断をコピーしました" : "コピーできませんでした")); }}>件数の診断をコピー</button>
    {copied && <span className="ml-2" role="status">{copied}</span>}
  </section>;
}
