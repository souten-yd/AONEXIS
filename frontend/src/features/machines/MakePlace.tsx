/** 新しく作るプロジェクトの「作る場所」（docs/one-desk.md）。使える機械が手元だけのときは、何も出さない。 */
import { useMemo } from "react";
import { stateLabel } from "./MachineParts";
import { HERE_NAME, useMachines, useOnMachines } from "./machines";

/** checking は、まだ OpenCode の有無を聞いている間。off は作れない（why が理由）。 */
export interface MakePlace { id: string; name: string; state: "ready" | "checking" | "asleep" | "off"; why: string }

const LAST = "control-deck:make-place";
const NO_CODE = "OpenCode を使えません";
/** 前に選んだ場所（手元は空の id）。 */
export const lastPlace = (): string => localStorage.getItem(LAST) ?? "";
export const rememberPlace = (id: string) => { try { localStorage.setItem(LAST, id); } catch { /* 覚えられなくても、今は選べる */ } };

/** 作れる場所。先頭は手元。手元だけのときは空。homeCode は、手元で OpenCode を使えるか。 */
export function useMakePlaces(homeCode: boolean): MakePlace[] {
  const { others } = useMachines();
  const awake = others.filter((item) => item.state === "ready").map((item) => item.id);
  const asked = useOnMachines<{ feature?: { enabled?: boolean } }>(awake, (on) => ({
    queryKey: ["opencode-status"], queryFn: () => on.api("/opencode/status"), staleTime: 60_000, retry: false,
  }));
  const known = asked.map(({ id, result }) => `${id}:${result.isPending ? "" : result.data ? !!result.data.feature?.enabled : true}`).join(" ");
  return useMemo(() => {
    if (!others.length) return [];
    const code = new Map(known.split(" ").map((one) => one.split(":") as [string, string]));
    return [{ id: "", name: HERE_NAME, state: homeCode ? "ready" : "off", why: homeCode ? "" : NO_CODE }, ...others.map((item): MakePlace => {
      const { id, name } = item;
      if (item.state === "ready") return code.get(id) === "false" ? { id, name, state: "off", why: NO_CODE } : { id, name, state: code.get(id) ? "ready" : "checking", why: "" };
      return { id, name, state: item.state === "asleep" && item.can_wake ? "asleep" : "off", why: stateLabel(item) };
    })];
  }, [others, homeCode, known]);
}

export const makePlaceBox = "flex min-h-11 min-w-0 flex-1 items-center gap-1.5 rounded-lg border border-zinc-300 bg-white pl-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";

export function MakePlaceSelect({ places, value, onPick, className = makePlaceBox }: { places: MakePlace[]; value: string; onPick: (place: MakePlace) => void; className?: string }) {
  if (places.length < 2) return null;
  return <label className={className}>
    <span className="shrink-0 text-[11px] text-zinc-500 dark:text-zinc-400">作る場所</span>
    <select aria-label="作る場所" value={value} className="min-h-11 min-w-0 flex-1 truncate bg-transparent pr-1 dark:bg-zinc-900"
      onChange={(event) => { const hit = places.find((item) => item.id === event.target.value); if (hit) onPick(hit); }}>
      {places.map((item) => <option key={item.id} value={item.id} disabled={item.state === "off"}>{item.name}{item.why && `（${item.why}）`}</option>)}
    </select>
  </label>;
}
