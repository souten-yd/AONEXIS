/** AI アシスタントのモデルの選び手（ふつうのチャットも OpenCode も同じ一覧）。
 *  一覧は種類ごとのまとまり（ローカル・OpenRouter・OpenCode（Zen）・Claude ほか）。普段は名前と一言だけで、
 *  細かい値（モデルの名前・コンテキスト）はエキスパートのときだけ出す。使えない経路のものは並べない（サーバーが絞る）。
 *  2026-11-27 利用者「Models のフロンティアから、AI アシスタントなどでも他のモデルとローカル LLM を選べるように」。 */
import { useQuery } from "@tanstack/react-query";
import { useMachine } from "../../api/machine";
import { useExpert } from "../commander/TeamRoles";

export interface ModelChoice {
  id: string; name: string; hint: string; external: boolean;
  /** ふつうのチャットで使える */ chat: boolean;
  /** OpenCode で使える */ code: boolean;
  detail: string;
  /** 手元の物が動く機械の名前（その画面の機械なら空） */ machine?: string;
  /** 眠っていて、選んでも起きない（理由は hint） */ off?: boolean;
}
export interface ModelChoiceGroup { id: string; label: string; models: ModelChoice[] }
export interface ModelChoices {
  base_url: string; groups: ModelChoiceGroup[]; default_model: string; secret: boolean;
  /** 鍵の会話で外部のモデルを選べない理由（サーバーが返す）と、外した数 */
  secret_reason?: string; hidden_external?: number;
  /** 拒否の除去（Maya）に対応するモデル（alias → モデルの既定）。載っていないモデルには入／切を出さない */
  ablate?: Record<string, { default: boolean }>;
  /** 一覧を返した機械が自分に付けている名前 */ machine?: string;
  /** 「自動」が今使うモデルの名前 */ auto?: string;
}

export const MODEL_CHOICES_KEY = "model-choices";

export function useModelChoices(enabled: boolean, conversationId: string | null, secret: boolean) {
  const { api } = useMachine();
  return useQuery({
    queryKey: [MODEL_CHOICES_KEY, conversationId ?? "", secret],
    queryFn: () => api<ModelChoices>(`/workflows/model-choices?secret=${secret ? "true" : "false"}${conversationId ? `&conversation=${encodeURIComponent(conversationId)}` : ""}`),
    staleTime: 30_000,
    enabled,
  });
}

export function findChoice(choices: ModelChoices | undefined, id: string): ModelChoice | undefined {
  for (const group of choices?.groups ?? []) {
    const hit = group.models.find((m) => m.id === id);
    if (hit) return hit;
  }
  return undefined;
}

/** OpenCode の既定のモデル（`provider/モデル`）を、一覧の id（会話のモデル）へ。 */
export function defaultChoiceId(choices: ModelChoices | undefined): string {
  const ref = choices?.default_model ?? "";
  return ref.startsWith("controldeck/") ? ref.slice("controldeck/".length) : ref;
}

/** 一覧を、動く機械ごとの「〇〇 の AI」に分ける。ほかの機械の物が 1 つも無い手元の画面では、今までの分け方のまま（own は null）。
 *  own は、一覧を返した機械の名前。ほかの機械の一覧を見ているときは、この画面での呼び名を渡す。 */
export function ownMachine(choices: ModelChoices | undefined, away: string): string | null {
  if (away) return away;
  return choices?.groups.some((group) => group.models.some((m) => m.machine)) ? choices.machine || "この機械" : null;
}

const isAuto = (m: ModelChoice) => m.id === "auto" && !m.external;
/** 動く所の名前。外へ出る物は「外部」。 */
const whereOf = (m: ModelChoice, own: string) => (m.external ? "外部" : m.machine || own);

/** 札に出す、動く所と名前。分けない画面では null（今までの札のまま）。 */
export function choiceName(choices: ModelChoices | undefined, own: string | null, id: string): string | null {
  const hit = own === null ? undefined : findChoice(choices, id);
  if (!hit || own === null) return null;
  return isAuto(hit) ? `自動（${[whereOf(hit, own), choices?.auto].filter(Boolean).join("・")}）` : `${whereOf(hit, own)}・${hit.name}`;
}

export function ModelSelect({ choices, own, value, onPick, mode, label = "モデル", className }: {
  choices: ModelChoices; own: string | null;
  /** いま選んでいるモデルの id（OpenCode のときは OpenCode で使うもの） */
  value: string;
  onPick: (choice: ModelChoice) => void; mode: "chat" | "code"; label?: string; className: string;
}) {
  const current = findChoice(choices, value);
  // 選べるのに動かない物は並べない（コードの作業では、OpenCode で使えない物）
  const groups = choices.groups.map((group) => ({ ...group, models: group.models.filter((m) => mode === "chat" || m.code || m.id === value) }));
  const option = (m: ModelChoice, text: string) => <option key={m.id} value={m.id} disabled={m.off} data-model-option={m.id}>{text}</option>;
  const named = (m: ModelChoice) => {
    const where = whereOf(m, own!);
    const rest = m.hint.replace(m.machine ? `${m.machine}・` : /^ローカル・/, "");
    return option(m, `${where}・${m.name} — ${rest}`);
  };
  const local = groups.find((group) => group.id === "local")?.models ?? [];
  const auto = local.find(isAuto);
  return (
    <select value={current ? value : ""} aria-label={label} className={className}
      onChange={(e) => { const hit = findChoice(choices, e.target.value); if (hit) onPick(hit); }}>
      {!current && <option value="">{(value !== "auto" && value) || (own === null ? "モデルを選択" : "AI を選ぶ")}</option>}
      {own === null ? groups.filter((group) => group.models.length).map((group) => (
        <optgroup key={group.id} label={group.label} data-model-group={group.id}>{group.models.map((m) => option(m, `${m.name} — ${m.hint}`))}</optgroup>
      )) : <>
        {auto && option(auto, choiceName(choices, own, auto.id)!)}
        {[...new Set(["", ...local.map((m) => m.machine ?? "")])].map((machine) => ({ machine, models: local.filter((m) => m !== auto && (m.machine ?? "") === machine) }))
          .filter(({ models }) => models.length).map(({ machine, models }) => (
            <optgroup key={machine} label={`${machine || own} の AI`} data-model-group={`machine:${machine}`}>{models.map(named)}</optgroup>
          ))}
        {groups.filter((group) => group.id !== "local" && group.models.length).map((group) => (
          <optgroup key={group.id} label={group.label} data-model-group={group.id}>{group.models.map(named)}</optgroup>
        ))}
      </>}
    </select>
  );
}

export function ModelPicker({ choices, own, value, onPick, mode }: {
  choices: ModelChoices; own: string | null; value: string; onPick: (choice: ModelChoice) => void; mode: "chat" | "code";
}) {
  const expert = useExpert();
  const current = findChoice(choices, value);
  return (
    <div className="min-w-0" data-model-picker>
      <ModelSelect choices={choices} own={own} value={value} onPick={onPick} mode={mode}
        className="w-full min-w-0 rounded-lg border border-zinc-300 bg-white px-2 py-1.5 text-base dark:border-zinc-700 dark:bg-zinc-900 sm:text-sm" />
      {current && (
        <p className="mt-1 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400" data-model-hint>
          {own === null || current.machine ? current.hint : current.hint.replace(/^ローカル/, own)}
          {mode === "chat" && !current.chat && "（ふつうのチャットでは使えません。OpenCode に切り替えると使います）"}
          {expert && current.detail && <span className="block font-mono" data-model-detail>{current.detail}</span>}
        </p>
      )}
    </div>
  );
}
