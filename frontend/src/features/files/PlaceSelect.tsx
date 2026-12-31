/** Files の置き場の選択。ほかの機械が使えるときは、機械ごとの置き場を 1 つの並びにする（手元だけなら、今までの選択のまま）。 */
import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { useMachine, type Machine } from "../../api/machine";
import { stateLabel } from "../machines/MachineParts";
import { HERE_NAME, useMachines, useOnMachines } from "../machines/machines";
import { recall, remember } from "../machines/seen";
import type { Preset } from "./fileView";

export const placesQuery = (machine: Machine) => ({
  queryKey: ["file-presets"], queryFn: () => machine.api<Preset[]>("/files/presets"), staleTime: 60_000, retry: false,
});

export function PlaceSelect({ presets, activePreset, path, setPath, className, wide }: {
  presets: Preset[]; activePreset?: Preset; path: string; setPath: (path: string) => void; className: string;
  /** 狭い幅で、機械の名前まで読めるように 1 行を使うときの姿。 */
  wide?: string;
}) {
  const machine = useMachine();
  const navigate = useNavigate();
  const { others } = useMachines();
  const lists = useOnMachines(["", ...others.map((item) => item.id)], (m) => ({
    ...placesQuery(m), enabled: m.here || others.some((item) => item.id === m.id && item.state === "ready"),
  }));
  useEffect(() => lists.forEach(({ id, result }) => remember(id, "places", result.data, (list) => list.map((preset) => ({ id: preset.path, name: preset.label })))));

  if (!others.length && machine.here) {
    return presets.length > 1 ? <select value={activePreset?.path ?? path} onChange={(e) => setPath(e.target.value)} className={className} aria-label="置き場を選択">
      {presets.map((preset) => <option key={preset.path} value={preset.path}>{preset.label}</option>)}
      {!activePreset && <option value={path}>{path}</option>}
    </select> : null;
  }

  const options = lists.flatMap(({ id, result }) => {
    const view = others.find((item) => item.id === id);
    const name = view?.name ?? HERE_NAME;
    const state = stateLabel(view);
    const places = result.data?.map((preset) => ({ path: preset.path, label: preset.label }))
      ?? recall(id, "places")?.rows.map((row) => ({ path: row.id, label: row.name })) ?? [];
    return (places.length ? places : id ? [{ path: "", label: "" }] : []).map((place) => ({
      value: `${id} ${place.path}`, id, path: place.path, text: `${name}${place.label && ` › ${place.label}`}${state && `（${state}）`}`,
    }));
  });
  const here = others.find((item) => item.id === machine.id)?.name ?? (machine.here ? HERE_NAME : machine.id);
  const wanted = `${machine.id} ${activePreset?.path ?? path}`;
  const current = options.some((option) => option.value === wanted) ? wanted : options.find((option) => !path && option.id === machine.id)?.value ?? "";
  return <select aria-label="置き場を選択" className={wide ?? className} value={current} onChange={(event) => {
    const next = options.find((option) => option.value === event.target.value);
    if (!next) return;
    if (next.id === machine.id) return setPath(next.path);
    const query = new URLSearchParams({ ...(next.id && { on: next.id }), ...(next.path && { path: next.path }) }).toString();
    navigate(`/files${query && `?${query}`}`);
  }}>
    {!current && <option value="">{here} › {path || "…"}</option>}
    {options.map((option) => <option key={option.value} value={option.value}>{option.text}</option>)}
  </select>;
}
