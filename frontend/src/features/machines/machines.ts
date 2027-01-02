/** 使える機械の一覧と、今の画面の機械の様子（docs/one-desk.md）。相手が居なければ、画面には何も足さない。 */
import { useEffect, useMemo, useReducer, useState } from "react";
import { QueryObserver, useMutation, useQuery, type QueryObserverOptions, type QueryObserverResult } from "@tanstack/react-query";
import { create } from "zustand";
import { api } from "../../api/client";
import { wakeNode } from "../../api/inferenceNodes";
import { placementKey, type Placement } from "../../api/placement";
import { MACHINES_KEY, machineOf, useMachine, type Machine } from "../../api/machine";
import { clientOf, shellClient } from "../../api/queryClient";
import { useAuth, useToasts } from "../../stores";
import { wasSeen } from "./seen";
import type { Rest } from "./mood";

export type MachineState = "ready" | "asleep" | "not_allowed" | "old_version" | "unreachable";
/** shell_refusal は、ほかは使えても端末だけを許されていないときの理由（使えるか、分からなければ空）。 */
export interface MachineView { id: string; name: string; state: MachineState; can_wake: boolean; message: string; shell_refusal?: string }

/** 手元の呼び名。 */
export const HERE_NAME = "この機械";

/** 起こしている機械（id → 押した時刻）。起きるか 3 分たつまで。 */
const WAKE_MS = 180_000;
const useWaking = create<{ since: Record<string, number>; set: (id: string, at: number) => void }>((set) => ({
  since: {}, set: (id, at) => set((s) => ({ since: { ...s.since, [id]: at } })),
}));
const wakingNow = (since: number | undefined) => !!since && Date.now() - since < WAKE_MS;

/** 手元のほかに使える機械。手元で相手の物を使えるのは管理者だけなので、ほかの利用者では聞かない。 */
export function useMachines() {
  const admin = useAuth((s) => s.can("settings.manage"));
  const since = useWaking((s) => s.since);
  const { data, isPending } = useQuery({
    queryKey: MACHINES_KEY,
    queryFn: async () => (await api<MachineView[]>("/at")).filter((item) => item.id && item.id !== "local"),
    enabled: admin, retry: false, staleTime: 15_000,
    refetchInterval: (query) => (!query.state.data?.length ? false
      : query.state.data.some((item) => item.state !== "ready" && wakingNow(since[item.id])) ? 3_000 : 30_000),
  }, shellClient);
  return useMemo(() => {
    const all = data ?? [];
    return {
      all, checking: admin && isPending,
      // 許可の無い機械は、前に開いたことがあるときだけ並べる（登録しただけの機械で行を増やさない）
      others: all.filter((item) => item.state !== "not_allowed" || wasSeen(item.id)),
    };
  }, [data, admin, isPending]);
}

export interface RestView { rest: Rest; rest_text: string; seen_at: number | null }
const NO_RESTS = new Map<string, RestView>();

/** 応答しない機械の見分け（こちらが休ませた記録があるか）。機械の様子（/placement。管理者でない人も読める）から、応答しない機械がある時だけ聞く。
 *  まだ読めていない間は空（その間、画面は「休んでいます」と言い切らない）。 */
export function useRests(wanted = true): Map<string, RestView> {
  const may = useAuth((s) => s.can("workflows.run"));
  const { data } = useQuery({ queryKey: placementKey, queryFn: () => api<Placement>("/placement"), enabled: may && wanted, retry: false, staleTime: 15_000 }, shellClient);
  return useMemo(() => (data ? new Map(data.machines.map((node) => [node.id, { rest: node.rest ?? "", rest_text: node.rest_text ?? "", seen_at: node.seen_at ?? null }])) : NO_RESTS), [data]);
}

/** 起こす（今ある口）。押したときだけ使う。 */
export function useWakeMachine(id: string) {
  const show = useToasts((s) => s.show);
  const since = useWaking((s) => s.since[id]);
  const set = useWaking((s) => s.set);
  const [, redraw] = useState(0);
  // 起きないまま時間が過ぎたら、もう一度押せるようにする
  useEffect(() => {
    if (!wakingNow(since)) return;
    const timer = window.setTimeout(() => redraw((n) => n + 1), since + WAKE_MS - Date.now() + 100);
    return () => window.clearTimeout(timer);
  }, [since]);
  const wake = useMutation({
    mutationFn: () => wakeNode(id),
    onMutate: () => set(id, Date.now()),
    onError: (error) => { set(id, 0); show(error instanceof Error ? error.message : "起こせませんでした", "error"); },
    onSettled: () => shellClient.invalidateQueries({ queryKey: MACHINES_KEY }),
  }, shellClient);
  return { waking: wakingNow(since), wake: () => { if (!wakingNow(since)) wake.mutate(); } };
}

/** 今の画面の機械の名前と様子。様子が分かるまでは、使える物として開く（寝ていれば、すぐ断りが返る）。 */
export function useMachineView(id?: string): { machine: Machine; name: string; view: MachineView | undefined; ready: boolean; missing: boolean; checking: boolean } {
  const current = useMachine();
  const machine = id === undefined ? current : machineOf(id);
  const { all, checking } = useMachines();
  const view = all.find((item) => item.id === machine.id);
  const missing = !machine.here && !checking && !view;
  return { machine, view, missing, checking: !machine.here && checking, name: machine.here ? HERE_NAME : view?.name || machine.id, ready: machine.here || (!missing && (!view || view.state === "ready")) };
}

/** 同じ問い合わせを、機械ごとの控えで並べて見る（一覧に手元と相手の物を並べる所だけが使う）。 */
export function useOnMachines<T>(ids: string[], options: (machine: Machine) => QueryObserverOptions<T>): { id: string; result: QueryObserverResult<T> }[] {
  const [, redraw] = useReducer((n: number) => n + 1, 0);
  const signature = JSON.stringify(ids);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const observers = useMemo(() => ids.map((id) => new QueryObserver<T>(clientOf(id), options(machineOf(id)))), [signature]);
  useEffect(() => {
    const stops = observers.map((observer) => observer.subscribe(redraw));
    return () => stops.forEach((stop) => stop());
  }, [observers]);
  useEffect(() => { observers.forEach((observer, i) => observer.setOptions(options(machineOf(ids[i])))); });
  return ids.map((id, i) => ({ id, result: observers[i].getCurrentResult() }));
}
