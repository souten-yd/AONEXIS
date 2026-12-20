/** 役割とモデル。役割ごとのモデルはここ、OpenCode の既定のモデルは Models の「フロンティアモデル」で選ぶ（二重に持たない）。
 * 計画・開発・調査・簡易検証・最終検証・評価・相談に別々のモデルを選ぶ。開発担当（子エージェント developer）は
 * 「開発」と同じモデル、Auto Advisor の相談先は「相談」のモデルで動く（別の選択欄は持たない）。
 * どの役割にもどのモデルでも選べる（全部同じでも全部違ってもよい。2026-11-22 利用者「変な制限は設けなくて良い」）。
 * 同じモデルが続けば載せ替えは起きない。同じ段に別のローカルがあれば、待ち時間が増える旨をお知らせだけ出す
 * （保存せずに確かめる API /opencode/roles/check の notes）。 */
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { SettingsGroup } from "../models/formControls";
import type { Workflow } from "./WorkflowExtensions";

export type RoleKey = "plan" | "build" | "research" | "quick_check" | "final_check" | "evaluate" | "advise";
export type Roles = Partial<Record<RoleKey, string>>;

interface RoleCheck {
  error: string;
  notes: string[];
  effective: Partial<Record<RoleKey, { model: string; explicit: boolean; stage: number }>>;
}

const STAGES: { n: number; title: string; hint: string; roles: { key: RoleKey; label: string; hint: string; fallback: string }[] }[] = [
  { n: 1, title: "① 計画", hint: "計画と指示書を作る（OpenCode の plan）", roles: [
    { key: "plan", label: "計画", hint: "計画・指示書を作るモデル", fallback: "既定のモデルで動く" },
  ] },
  { n: 2, title: "② 作る", hint: "開発と、その間に呼ぶ子エージェント", roles: [
    { key: "build", label: "開発", hint: "実装するモデル（build）。実装を任せる子エージェント（開発担当）もこのモデルで動きます", fallback: "既定のモデルで動く" },
    { key: "research", label: "調査", hint: "コードや資料を読む・探す子エージェント", fallback: "開発と同じ" },
    { key: "quick_check", label: "簡易検証", hint: "変更の直後にテストや関門を流す子エージェント", fallback: "開発と同じ" },
  ] },
  { n: 3, title: "③ 確かめる", hint: "最終検証と評価", roles: [
    { key: "final_check", label: "最終検証", hint: "完了の前に差分を読むレビュー役（reviewer など）", fallback: "計画と同じ" },
    { key: "evaluate", label: "評価", hint: "完成物を目的に照らして評価する子エージェント", fallback: "計画と同じ" },
  ] },
  { n: 4, title: "④ 行き詰まったとき", hint: "Auto Advisor（開発ワークフロー）を使うときだけ", roles: [
    { key: "advise", label: "相談", hint: "行き詰まったときに助言するモデル", fallback: "既定のモデルと同じ" },
  ] },
];

/** 役割の表示名（AI アシスタントのヘッダの「役割ごとのモデル」一覧もこれを使う） */
export const ROLE_LABELS: [RoleKey, string][] = STAGES.flatMap((stage) => stage.roles.map((r): [RoleKey, string] => [r.key, r.label]));

export function RolesPanel({ value, onChange, editable, onProblem }: {
  value: Workflow; onChange: (next: Workflow) => void; editable: boolean; onProblem?: (message: string | null) => void;
}) {
  const roles: Roles = value.roles ?? {};
  const cloud = value.cloud_models ?? [];
  const check = useQuery({
    queryKey: ["opencode-roles-check", JSON.stringify(roles)],
    queryFn: () => api<RoleCheck>("/opencode/roles/check", { method: "POST", json: { roles } }),
    placeholderData: (previous) => previous,
  });
  const error = check.data?.error ?? "";
  useEffect(() => { onProblem?.(error || null); }, [error, onProblem]);
  const field = "mt-1 min-h-11 w-full truncate pr-8 text-ellipsis rounded-xl border border-zinc-300 bg-white px-3 text-sm disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900";
  // 相談は Auto Advisor を使うときだけ働く。使わないときは薄く出す（選んでおくことはできる）
  const adviseUsed = value.auto_advisor !== "off" && Boolean(value.installed?.auto_advisor);
  const set = (key: RoleKey, next: string) => onChange({ ...value, roles: { ...roles, [key]: next } });
  return (
    <SettingsGroup title="役割とモデル" description="役割ごとに使うモデルを選びます。選ばない役割は既定のモデルで動き、同じモデルが続くときは載せ替えません">
      <div role="group" aria-label="既定のモデル" className="space-y-1 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50">
        <p className="text-xs font-semibold">既定のモデル</p>
        <p className="text-[11px] text-zinc-500">役割でモデルを選ばなければ、このモデルで動きます。選ぶ場所は Models の「フロンティアモデル」の「OpenCode のモデル」に一本化しました（AI アシスタントの札もそこを読みます）。</p>
        <Link to="/models?tab=frontier" className="inline-flex min-h-11 items-center text-xs font-medium text-accent-700 underline dark:text-accent-400">
          Models で OpenCode のモデルを選ぶ
        </Link>
      </div>
      {STAGES.map((stage) => (
        <section key={stage.n} aria-label={stage.title}
          className={`space-y-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50 ${stage.n === 4 && !adviseUsed ? "opacity-60" : ""}`}>
          <div>
            <h4 className="text-xs font-semibold">{stage.title}</h4>
            <p className="text-[11px] text-zinc-500">{stage.n === 4 && !adviseUsed ? "（相談を使うときだけ）" : stage.hint}</p>
          </div>
          {stage.roles.map((role) => {
            const current = roles[role.key] ?? "";
            const effective = check.data?.effective?.[role.key];
            const stale = current.startsWith("cloud:") && !cloud.some((m) => m.id === current);
            return (
              <label key={role.key} className="block text-xs">{role.label}
                <select aria-label={`${stage.title} ${role.label}のモデル`} value={current} disabled={!editable}
                  onChange={(e) => set(role.key, e.target.value)} className={field}>
                  <option value="">{role.fallback}</option>
                  <option value="auto">auto（Models で選んだランタイム）</option>
                  {(value.models ?? []).map((m) => <option key={m.alias} value={m.alias}>{m.alias}{m.runtime ? `（${m.runtime}）` : ""}</option>)}
                  {cloud.length > 0 && (
                    <optgroup label="外部（フロンティア）— 外部へ送信">
                      {cloud.map((m) => <option key={m.id} value={m.id}>外部｜{m.name}</option>)}
                    </optgroup>
                  )}
                  {stale && <option value={current}>{current}（いまは使えないので既定で動きます）</option>}
                </select>
                <span className="text-[11px] text-zinc-500">
                  {role.hint}{effective ? ` ／ いま使うモデル: ${effective.model}` : ""}
                </span>
                {stale && (
                  <span role="note" className="mt-1 block rounded-lg bg-zinc-100 px-2 py-1.5 text-[11px] leading-relaxed text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                    この外部モデルはいま使えないので、既定で動きます（Models → Frontier で、モデルと OpenCode からの送信を確かめてください）。
                  </span>
                )}
                {current.startsWith("cloud:") && !stale && (
                  <span role="note" className="mt-1 block rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
                    外部へ送信: この役割に渡す内容が外部へ送られます。秘密の会話・特許の流れでは、ローカルのモデルに替わります。
                  </span>
                )}
              </label>
            );
          })}
        </section>
      ))}
      <ChildModelSection value={value} onChange={onChange} editable={editable} field={field} />
      <p className="text-[11px] text-zinc-500">秘密の会話・特許の流れでは、自動でローカルのモデルだけを使います。</p>
      <div aria-live="polite" className="space-y-2">
        {(check.data?.notes ?? []).filter((n) => n.includes("載せ替え") || n.includes("別の目")).map((note) => (
          <p key={note} role="note" className="rounded-xl bg-zinc-100 px-3 py-2 text-xs leading-relaxed text-zinc-700 dark:bg-zinc-800 dark:text-zinc-200">
            お知らせ: {note}
          </p>
        ))}
      </div>
    </SettingsGroup>
  );
}

const CHILD_MODES: { key: "parent" | "model" | "auto"; label: string; hint: string }[] = [
  { key: "parent", label: "親と同じ", hint: "子も親と同じモデルで動きます。同じモデルを使う子は、モデルの同時数までしか並びません" },
  { key: "model", label: "指定する", hint: "子（調査・簡易検証・最終検証・評価・UI 検証）を、選んだモデルで動かします。別の機械のモデルにすると、親の GPU を取り合いません" },
  { key: "auto", label: "自動", hint: "親のモデルが同時 1 のときだけ、空いている別のモデルへ子を回します。回せなければ 1 つずつ順に動かします" },
];

type ChildChoice = NonNullable<Workflow["child_choices"]>[number];
const KIND_GROUP: Record<ChildChoice["kind"], string> = {
  local: "この PC", node: "別の機械（登録ノード）", runpod: "RunPod（費用あり・外部）", cloud: "外部のクラウド（費用あり・外部）", zen: "OpenCode Go（定額の枠・外部）",
};
/** 行き先の印: 手元／外部、費用あり。色だけに頼らず言葉で出す */
export const childMarks = (c: ChildChoice) => [c.tier === "external" ? "外部" : "手元", ...(c.cost === "paid" ? ["費用あり"] : [])].join("・");

/** 子エージェントのモデル。ふだんは 1 つの選択で済ませ、使えないときの動きと自動の候補はエキスパートで開く。
 * 役割ごとに選んだモデル（上の一覧）が先で、ここは選んでいない子にだけ効く。
 * 外部の行き先は選べるが、秘密の会話・守る条件のある作業では使われず親のモデルへ戻る（判定は caller_tier の 1 か所）。 */
function ChildModelSection({ value, onChange, editable, field }: {
  value: Workflow; onChange: (next: Workflow) => void; editable: boolean; field: string;
}) {
  const mode = value.child_mode ?? "parent";
  const choices = value.child_choices ?? [];
  const current = CHILD_MODES.find((m) => m.key === mode) ?? CHILD_MODES[0];
  const first = choices.find((c) => c.kind === "node") ?? choices[0];
  const pick = (next: "parent" | "model" | "auto") =>
    onChange({ ...value, child_mode: next, child_model: next === "model" ? value.child_model || first?.alias || "" : value.child_model });
  const kinds = (Object.keys(KIND_GROUP) as ChildChoice["kind"][]).filter((k) => choices.some((c) => c.kind === k));
  const order: ChildChoice["kind"][] = ["node", ...kinds.filter((k) => k !== "node")];   // 別の機械を先頭に
  const external = choices.some((c) => c.tier === "external");
  return (
    <section aria-label="子エージェントのモデル" data-child-model className="space-y-2 rounded-xl bg-zinc-50 p-3 dark:bg-zinc-800/50">
      <div>
        <h4 className="text-xs font-semibold">子エージェントのモデル</h4>
        <p className="text-[11px] text-zinc-500">reviewer・ui-verifier などの子は裏で動きます。同時 1 のモデルだと親と取り合うので、別の機械や外部のモデルへ回せます。</p>
      </div>
      <label className="block text-xs">選び方
        <select aria-label="子エージェントのモデルの選び方" value={mode} disabled={!editable}
          onChange={(e) => pick(e.target.value as "parent" | "model" | "auto")} className={field}>
          {CHILD_MODES.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
        </select>
        <span className="text-[11px] text-zinc-500">{current.hint}</span>
      </label>
      {mode === "model" && (
        <label className="block text-xs">子のモデル
          <select aria-label="子のモデル" value={value.child_model ?? ""} disabled={!editable}
            onChange={(e) => onChange({ ...value, child_model: e.target.value })} className={field}>
            {[...new Set(order)].map((kind) => (
              <optgroup key={kind} label={KIND_GROUP[kind]}>
                {choices.filter((c) => c.kind === kind).map((c) => (
                  <option key={c.alias} value={c.alias}>{c.label}{c.kind === "local" ? "" : `（${c.machine}）`}［{childMarks(c)}］</option>
                ))}
              </optgroup>
            ))}
          </select>
        </label>
      )}
      {mode !== "parent" && external && (
        <p data-child-locked role="note" className="rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          「外部」の行き先へは、子に渡す内容が外へ出ます。秘密の会話・守る条件のある作業では使われず、親のモデルへ戻ります（守る資料は、子のモデルがどこでも出ません）。
          「費用あり」の行き先は、自動では使わず、下の候補に入れたものだけを使います。
        </p>
      )}
      {mode !== "parent" && (
        <details className="text-xs">
          <summary className="min-h-11 cursor-pointer py-3 font-medium">エキスパート: 使えないとき・自動の候補</summary>
          <label className="block">そのモデルが使えない（眠っている・応答が無い）とき
            <select aria-label="子のモデルが使えないときの動き" value={value.child_unavailable ?? "parent"} disabled={!editable}
              onChange={(e) => onChange({ ...value, child_unavailable: e.target.value as "parent" | "wait" })} className={field}>
              <option value="parent">親のモデルへ戻す（既定）</option>
              <option value="wait">空くのを待つ</option>
            </select>
          </label>
          {mode === "auto" && (
            <label className="mt-2 block">自動の候補（上から順に使えるものを選びます。空なら手元の無料のノードだけ。外部・費用ありは入れたものだけ）
              <input aria-label="自動の候補" value={(value.child_candidates ?? []).join(", ")} disabled={!editable}
                placeholder={choices.filter((c) => c.kind === "node" && c.tier === "local").map((c) => c.alias).join(", ") || "モデル名をカンマで区切る"}
                onChange={(e) => onChange({ ...value, child_candidates: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })}
                className={field} />
              <span className="text-[11px] text-zinc-500">選べるもの: {choices.map((c) => `${c.alias}［${childMarks(c)}］`).join("、") || "なし"}</span>
            </label>
          )}
        </details>
      )}
    </section>
  );
}
