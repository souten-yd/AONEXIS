import { Link } from "react-router-dom";
import type { CpuLlmInfo, LlmOptions } from "../../api/news";
import { settingsSelectClass } from "../settings/primitives";
import { sizeText } from "./ImagegenTiers";

/** モデルの選択肢。ローカル → クラウドの無料（印つき）→ クラウドの有料（警告つき。2026-11-23 利用者「有料モデルをニュースに使っても良い」）。 */
export function ModelSelect({ name, value, options, disabled, onChange, cpu, testId }: {
  name: string; value: string; options: LlmOptions | undefined; disabled: boolean; onChange: (v: string) => void; cpu?: { id: string; label: string }; testId?: string;
}) {
  const known = [...(cpu ? [cpu.id] : []), ...(options?.local ?? []).map((m) => m.id), ...(options?.cloud ?? []).map((m) => m.id)];
  const free = (options?.cloud ?? []).filter((m) => m.free);
  const paid = (options?.cloud ?? []).filter((m) => !m.free);
  return (
    <select aria-label={name} data-testid={testId} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} className={`${settingsSelectClass} w-full min-w-0`}>
      {!known.includes(value) && <option value={value}>{value}（一覧にありません）</option>}
      {cpu && <optgroup label="CPU（GPU を使わない）"><option value={cpu.id}>{cpu.label}</option></optgroup>}
      <optgroup label={cpu ? "この PC（GPU）" : "この PC"}>{(options?.local ?? [{ id: "auto", name: "auto" }]).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</optgroup>
      {free.length > 0 && <optgroup label="クラウド（無料）">{free.map((m) => <option key={m.id} value={m.id}>無料 · {m.name}</option>)}</optgroup>}
      {paid.length > 0 && <optgroup label="クラウド（有料）">{paid.map((m) => <option key={m.id} value={m.id}>有料 · {m.name}</option>)}</optgroup>}
    </select>
  );
}

const alertClass = "rounded-lg border border-amber-600/40 bg-amber-500/10 p-2 text-xs text-amber-800 dark:text-amber-300";

/** 選んだモデルで、いま動かない・費用がかかるときだけの案内（問題が無ければ何も出さない）。 */
export function ModelNote({ model, options, cpu }: { model: string; options: LlmOptions | undefined; cpu?: CpuLlmInfo }) {
  if (model.startsWith("cpu:")) {
    if (cpu && !cpu.installed) return <p role="alert" data-testid="prep-cpu-missing" className={alertClass}>CPU の LLM のモデルが未導入なので、下ごしらえをしません（{sizeText(cpu.megabytes)}）。{" "}
      <Link to="/settings/features#feature-news-cpu-llm" className="font-semibold underline">機能と拡張を開く</Link></p>;
    if (cpu && !cpu.runtime_ready) return <p role="alert" data-testid="prep-cpu-runtime" className={alertClass}>llama.cpp のランタイムが未導入なので、下ごしらえをしません。{" "}
      <Link to="/settings/features#feature-llama-cpp" className="font-semibold underline">機能と拡張を開く</Link></p>;
    return null;
  }
  if (!model.startsWith("cloud:")) return null;
  const found = options?.cloud.find((m) => m.id === model);
  return (
    <>
      {options && !options.egress && <p role="alert" data-testid="egress-missing" className={alertClass}>外部への送信が許可されていないので、この作業は動きません（この PC のモデルへは切り替えません）。「{options.caller_label}」を許可してください。{" "}
        <Link to="/settings/guard" className="font-semibold underline">守りと費用を開く</Link></p>}
      {found && !found.free && <p role="status" className="text-xs text-amber-700 dark:text-amber-400">有料のモデルです。使った分の費用がかかります（月の上限が効きます）。</p>}
    </>
  );
}
