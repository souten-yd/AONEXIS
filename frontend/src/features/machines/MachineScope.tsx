/** ほかの機械でも動く画面の外枠。URL の `?on=` の機械へ宛先と控えをそろえ、機械が替わったら中を作り直す
 *  （開いていた面・途中の入力・選んだ物を、別の機械へ持ち越さない）。 */
import { useEffect, useRef } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { MachineContext, machineOf, validMachine } from "../../api/machine";
import { clientOf } from "../../api/queryClient";
import { useMachineView } from "./machines";

export function OnMachine({ id, children }: { id: string; children: React.ReactNode }) {
  return <MachineContext.Provider key={id} value={machineOf(id)}>
    <QueryClientProvider client={clientOf(id)}>{children}</QueryClientProvider>
  </MachineContext.Provider>;
}

/** 寝ていた機械が起きたら、前に読んだ控えを読み直す。 */
function Refresh() {
  const { machine, ready } = useMachineView();
  const was = useRef(ready);
  useEffect(() => {
    if (ready && !was.current) void clientOf(machine.id).invalidateQueries();
    was.current = ready;
  }, [ready, machine]);
  return null;
}

export function MachineScope({ children }: { children: React.ReactNode }) {
  const [params] = useSearchParams();
  const on = params.get("on") ?? "";
  if (on && !validMachine(on)) return <p role="alert" className="p-6 text-sm text-zinc-500">機械の指定が正しくありません。</p>;
  return <OnMachine id={on}>{on && <Refresh />}{children}</OnMachine>;
}
