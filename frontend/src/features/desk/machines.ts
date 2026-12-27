/** 写しと添付で使う、ほかの機械の一覧（docs/one-desk.md）。使える機械が無ければ、画面には何も足さない。 */
import { useMemo } from "react";
import { useMachines, type MachineView } from "../machines/machines";

/** 写しの口での、手元（この機械）の id。画面の中（api/machine.ts）では空。 */
export const HERE = "local";
export const copyId = (machine: string) => machine || HERE;

export type OtherMachine = MachineView;
export interface Place { machine: string; path: string }

/** 許可をもらっている機械。 */
export function useOtherMachines(): OtherMachine[] {
  const { all } = useMachines();
  return useMemo(() => all.filter((item) => item.state !== "not_allowed"), [all]);
}
