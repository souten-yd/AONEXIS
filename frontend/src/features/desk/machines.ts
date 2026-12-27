/** 写しと添付で使う、ほかの機械の一覧（docs/one-desk.md）。使える機械が無ければ、画面には何も足さない。 */
import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useAuth } from "../../stores";

/** 手元（この機械）の id。 */
export const HERE = "local";

export interface OtherMachine { id: string; name: string; state: "ready" | "asleep" | "not_allowed" | "old_version" | "unreachable"; can_wake: boolean; message: string }
export interface Place { machine: string; path: string }

/** 許可をもらっている機械。使えるのは管理者だけなので、ほかの利用者では聞かない。watch の間は、起きるのを待って何度も聞く。 */
export function useOtherMachines(watch = false): OtherMachine[] {
  const admin = useAuth((s) => s.can("settings.manage"));
  const { data } = useQuery({
    queryKey: ["at"], queryFn: () => api<OtherMachine[]>("/at"), enabled: admin, retry: false, staleTime: 15_000, refetchInterval: watch ? 3000 : false,
  });
  return useMemo(() => (Array.isArray(data) ? data.filter((item) => item.state !== "not_allowed") : []), [data]);
}
