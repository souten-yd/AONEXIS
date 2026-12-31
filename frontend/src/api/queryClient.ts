import { QueryClient } from "@tanstack/react-query";

const make = () => new QueryClient({ defaultOptions: { queries: { staleTime: 5000, retry: 1, refetchOnWindowFocus: false } } });

/** 手元の控え。上の帯・通知・設定・Home など、いつも手元を見る物が使う。 */
export const shellClient = make();

const others = new Map<string, QueryClient>();

/** 機械ごとの控え。同じ道のファイルやプロジェクトが、別の機械の物と混ざらないように分ける。 */
export function clientOf(machine: string): QueryClient {
  if (!machine) return shellClient;
  let client = others.get(machine);
  if (!client) others.set(machine, client = make());
  return client;
}

/** ほかの機械の控えを捨てる（ログアウトしたとき）。 */
export function dropMachineClients(): void {
  others.forEach((client) => client.clear());
  others.clear();
}
